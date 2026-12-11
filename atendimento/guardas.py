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

from .mascaramento import mascarar, mascarar_texto
from .observabilidade import conversa

logger = logging.getLogger(__name__)

MENSAGEM_DE_MODELO_INDISPONIVEL = (
    "Estou com uma dificuldade técnica para responder agora. "
    "Tente de novo em alguns instantes, por favor."
)


def mascarar_retorno_da_tool(
    tool: BaseTool,
    args: dict[str, Any],
    tool_context: ToolContext,
    tool_response: dict[str, Any],
) -> dict[str, Any] | None:
    """after_tool_callback: o que a tool devolveu só segue adiante mascarado."""
    if not isinstance(tool_response, dict):
        return None
    return mascarar(tool_response)


def mascarar_antes_do_modelo(callback_context: CallbackContext, llm_request: LlmRequest) -> None:
    """before_model_callback: troca o conteúdo por cópias mascaradas.

    Devolve None para a chamada ao modelo seguir normalmente.
    """
    llm_request.contents = [_mascarar_conteudo(conteudo) for conteudo in llm_request.contents]
    return None


def _mascarar_conteudo(conteudo: types.Content) -> types.Content:
    # Cópias, e não edição no lugar: os objetos podem ser os mesmos da sessão.
    return conteudo.model_copy(update={"parts": [_mascarar_parte(p) for p in conteudo.parts or []]})


def _mascarar_parte(parte: types.Part) -> types.Part:
    if parte.text:
        return parte.model_copy(update={"text": mascarar_texto(parte.text)})
    if parte.function_response and parte.function_response.response:
        resposta = parte.function_response.model_copy(
            update={"response": mascarar(parte.function_response.response)}
        )
        return parte.model_copy(update={"function_response": resposta})
    if parte.function_call and parte.function_call.args:
        chamada = parte.function_call.model_copy(
            update={"args": mascarar(parte.function_call.args)}
        )
        return parte.model_copy(update={"function_call": chamada})
    return parte


def responder_quando_o_modelo_falha(
    callback_context: CallbackContext, llm_request: LlmRequest, error: Exception
) -> LlmResponse:
    """on_model_error_callback: timeout, 503 ou cota do modelo viram uma resposta
    educada ao cliente e um erro no log, em vez de uma exceção na conversa."""
    with conversa(callback_context.session.id):
        logger.error(
            "chamada ao modelo falhou",
            extra={"erro_tipo": type(error).__name__, "erro": str(error)[:300]},
        )
    return LlmResponse(
        content=types.Content(
            role="model", parts=[types.Part(text=MENSAGEM_DE_MODELO_INDISPONIVEL)]
        )
    )
