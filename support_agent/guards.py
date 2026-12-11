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
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.tools import ToolContext
from google.adk.tools.base_tool import BaseTool
from google.genai import types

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
