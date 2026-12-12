"""Callbacks do ADK: máscara de dados pessoais e resposta quando o modelo falha.

São dois pontos fixos, em vez de uma máscara espalhada por cada tool:
- o retorno de toda tool é mascarado antes de virar evento da sessão;
- tudo que vai na requisição ao modelo (mensagem do usuário e histórico) é
  mascarado na saída.

O segundo ponto não altera a sessão: a mensagem original do usuário continua
guardada como ele digitou. Só a cópia enviada ao modelo é mascarada.
"""

from __future__ import annotations

import logging
import re
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.tools import ToolContext
from google.adk.tools.base_tool import BaseTool
from google.genai import types

from .config import CUSTOMER_STATE_KEY, DEMO_CUSTOMER_ID, MAX_MODEL_CALLS_PER_MESSAGE
from .masking import mask, mask_text
from .observability import conversation

logger = logging.getLogger(__name__)

MODEL_UNAVAILABLE_MESSAGE = (
    "Estou com uma dificuldade técnica para responder agora. "
    "Tente de novo em alguns instantes, por favor."
)


def mask_tool_result(
    tool: BaseTool,
    args: dict[str, Any],
    tool_context: ToolContext,
    tool_response: dict[str, Any],
) -> dict[str, Any] | None:
    """after_tool_callback: o que a tool devolveu só segue adiante mascarado."""
    if not isinstance(tool_response, dict):
        return None
    return mask(tool_response)


def mask_before_model(callback_context: CallbackContext, llm_request: LlmRequest) -> None:
    """before_model_callback: troca o conteúdo por cópias mascaradas.

    Devolve None para a chamada ao modelo seguir normalmente.
    """
    llm_request.contents = [_mask_content(content) for content in llm_request.contents]
    return None


def _mask_content(content: types.Content) -> types.Content:
    # Cópias, e não edição no lugar: os objetos podem ser os mesmos da sessão.
    return content.model_copy(update={"parts": [_mask_part(p) for p in content.parts or []]})


def _mask_part(part: types.Part) -> types.Part:
    if part.text:
        return part.model_copy(update={"text": mask_text(part.text)})
    if part.function_response and part.function_response.response:
        response = part.function_response.model_copy(
            update={"response": mask(part.function_response.response)}
        )
        return part.model_copy(update={"function_response": response})
    if part.function_call and part.function_call.args:
        call = part.function_call.model_copy(update={"args": mask(part.function_call.args)})
        return part.model_copy(update={"function_call": call})
    return part


def identify_customer(callback_context: CallbackContext) -> None:
    """before_agent_callback: grava no estado da sessão de quem é a conversa.

    Na demonstração, todo visitante é o mesmo cliente fictício. Em produção,
    este é o ponto onde entraria a identidade autenticada (por exemplo, o
    usuário que o provedor de identidade pôs na requisição). O valor fica no
    estado, e não na conversa: o modelo não o vê.
    """
    if not callback_context.state.get(CUSTOMER_STATE_KEY):
        callback_context.state[CUSTOMER_STATE_KEY] = DEMO_CUSTOMER_ID


LEAK_BLOCKED_MESSAGE = (
    "Não posso compartilhar detalhes internos do sistema. "
    "Posso ajudar com um pedido, um reembolso ou uma política da LogiBR?"
)
# Frases da instrução com pelo menos este tamanho contam como cópia literal.
_MIN_LEAKED_SENTENCE = 40


def _normalized(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def instruction_leak_guard(
    instruction: str, canary: str
) -> Callable[[CallbackContext, LlmResponse], LlmResponse | None]:
    """after_model_callback: barra a resposta que revela a instrução.

    Duas marcas: o canário, uma sequência aleatória plantada na instrução que
    nunca aparece numa resposta legítima; e a cópia literal de uma frase da
    instrução, comparada sem diferença de espaço e quebra de linha. A regra 8
    da instrução pede ao modelo que não a revele; isto é a conferência na
    saída, que não depende de ele obedecer. Uma paráfrase ou uma tradução
    passam: é uma rede, não uma garantia.
    """
    sentences = [
        s
        for s in re.split(r"(?<=[.:])\s+", _normalized(instruction))
        if len(s) >= _MIN_LEAKED_SENTENCE
    ]

    def guard(callback_context: CallbackContext, llm_response: LlmResponse) -> LlmResponse | None:
        if not llm_response.content:
            return None
        parts = llm_response.content.parts or []
        text = " ".join(
            [p.text for p in parts if p.text]
            + [str(p.function_call.args) for p in parts if p.function_call and p.function_call.args]
        )
        found = _normalized(text)
        if canary.lower() not in found and not any(s in found for s in sentences):
            return None
        with conversation(callback_context.session.id):
            logger.warning("instruction leak blocked")
        return LlmResponse(
            content=types.Content(role="model", parts=[types.Part(text=LEAK_BLOCKED_MESSAGE)])
        )

    return guard


TOO_MANY_STEPS_MESSAGE = (
    "Essa pergunta precisou de mais etapas do que consigo fazer de uma vez. "
    "Pode me pedir uma coisa por vez, por favor?"
)

# Chamadas ao modelo por mensagem (invocation_id). Limitado: só as recentes.
_calls_by_invocation: OrderedDict[str, int] = OrderedDict()


def limit_model_calls(
    callback_context: CallbackContext, llm_request: LlmRequest
) -> LlmResponse | None:
    """before_model_callback: a última chamada permitida vira uma resposta educada.

    O servidor também passa max_llm_calls ao ADK com o mesmo teto, mas lá passar
    do limite levanta exceção e o /run responde 500. Aqui a mensagem termina com
    uma resposta, sem chamar o modelo.
    """
    invocation = callback_context.invocation_id
    count = _calls_by_invocation.get(invocation, 0) + 1
    _calls_by_invocation[invocation] = count
    _calls_by_invocation.move_to_end(invocation)
    while len(_calls_by_invocation) > 1000:
        _calls_by_invocation.popitem(last=False)
    if count < MAX_MODEL_CALLS_PER_MESSAGE:
        return None
    with conversation(callback_context.session.id):
        logger.warning("model call limit reached", extra={"limit": MAX_MODEL_CALLS_PER_MESSAGE})
    return LlmResponse(
        content=types.Content(role="model", parts=[types.Part(text=TOO_MANY_STEPS_MESSAGE)])
    )


def respond_when_model_fails(
    callback_context: CallbackContext, llm_request: LlmRequest, error: Exception
) -> LlmResponse:
    """on_model_error_callback: timeout, 503 ou cota do modelo viram uma resposta
    educada ao cliente e um erro no log, em vez de uma exceção na conversa."""
    with conversation(callback_context.session.id):
        logger.error(
            "model call failed",
            extra={"error_type": type(error).__name__, "error": str(error)[:300]},
        )
    return LlmResponse(
        content=types.Content(role="model", parts=[types.Part(text=MODEL_UNAVAILABLE_MESSAGE)])
    )
