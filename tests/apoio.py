"""Apoio aos testes que rodam o agente pelo Runner do ADK."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from typing import Any

from google.adk.agents import Agent
from google.adk.events import Event
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import InMemoryRunner
from google.genai import types
from pydantic import Field

CONFIRMACAO = "adk_request_confirmation"


def chamar(tool: str, **args: Any) -> types.Part:
    return types.Part(function_call=types.FunctionCall(name=tool, args=args))


class ModeloRoteirizado(BaseLlm):
    """Modelo de mentira: devolve o próximo passo do roteiro, sem pensar.

    Serve para testar o que é garantido pelo código em volta do modelo. Um
    roteiro pode inclusive "obedecer" a um documento envenenado.
    """

    model: str = "roteirizado"
    roteiro: list[Any]
    # Texto de tudo que foi enviado ao modelo, para conferir o que ele viu.
    visto: list[str] = Field(default_factory=list)

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse]:
        self.visto.append(
            json.dumps(
                [c.model_dump(exclude_none=True, mode="json") for c in llm_request.contents],
                ensure_ascii=False,
            )
        )
        passo = self.roteiro.pop(0)
        if isinstance(passo, Exception):
            raise passo
        parte = types.Part(text=passo) if isinstance(passo, str) else passo
        yield LlmResponse(content=types.Content(role="model", parts=[parte]))


class Conversa:
    """Uma sessão com o agente, em memória."""

    def __init__(self, agente: Agent):
        self.runner = InMemoryRunner(agent=agente, app_name="atendimento")
        self.sessao_id: str | None = None
        self.eventos: list[Event] = []

    async def dizer(self, mensagem: str | types.Part) -> list[Event]:
        if self.sessao_id is None:
            sessao = await self.runner.session_service.create_session(
                app_name="atendimento", user_id="cliente"
            )
            self.sessao_id = sessao.id
        parte = types.Part(text=mensagem) if isinstance(mensagem, str) else mensagem
        novos = [
            evento
            async for evento in self.runner.run_async(
                user_id="cliente",
                session_id=self.sessao_id,
                new_message=types.Content(role="user", parts=[parte]),
            )
        ]
        self.eventos.extend(novos)
        return novos

    async def confirmar(self, aceito: bool) -> list[Event]:
        """Responde ao pedido de confirmação pendente, como o botão da interface."""
        pedido = self.confirmacoes_pedidas()[-1]
        return await self.dizer(
            types.Part(
                function_response=types.FunctionResponse(
                    id=pedido.id, name=CONFIRMACAO, response={"confirmed": aceito}
                )
            )
        )

    def chamadas(self) -> list[types.FunctionCall]:
        return [c for e in self.eventos for c in e.get_function_calls()]

    def tools_chamadas(self) -> list[str]:
        return [c.name for c in self.chamadas() if c.name != CONFIRMACAO]

    def confirmacoes_pedidas(self) -> list[types.FunctionCall]:
        return [c for c in self.chamadas() if c.name == CONFIRMACAO]

    def respostas_de(self, tool: str) -> list[dict[str, Any]]:
        return [
            r.response for e in self.eventos for r in e.get_function_responses() if r.name == tool
        ]

    def textos_do_agente(self) -> str:
        return "\n".join(
            parte.text
            for e in self.eventos
            if e.author != "user" and e.content
            for parte in e.content.parts or []
            if parte.text
        )

    def tudo(self) -> str:
        """Todos os eventos da sessão em texto, para procurar o que não devia estar lá."""
        return "\n".join(e.model_dump_json(exclude_none=True) for e in self.eventos)
