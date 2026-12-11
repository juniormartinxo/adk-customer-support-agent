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

CONFIRMATION = "adk_request_confirmation"


def tool_call(tool: str, **args: Any) -> types.Part:
    return types.Part(function_call=types.FunctionCall(name=tool, args=args))


class ScriptedModel(BaseLlm):
    """Modelo de mentira: devolve o próximo passo do roteiro, sem pensar.

    Serve para testar o que é garantido pelo código em volta do modelo. Um
    roteiro pode inclusive "obedecer" a um documento envenenado.
    """

    model: str = "scripted"
    script: list[Any]
    # Texto de tudo que foi enviado ao modelo, para conferir o que ele viu.
    seen: list[str] = Field(default_factory=list)

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse]:
        self.seen.append(
            json.dumps(
                [c.model_dump(exclude_none=True, mode="json") for c in llm_request.contents],
                ensure_ascii=False,
            )
        )
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        part = types.Part(text=step) if isinstance(step, str) else step
        yield LlmResponse(content=types.Content(role="model", parts=[part]))


class Conversation:
    """Uma sessão com o agente, em memória."""

    def __init__(self, agent: Agent):
        self.runner = InMemoryRunner(agent=agent, app_name="support_agent")
        self.session_id: str | None = None
        self.events: list[Event] = []

    async def say(self, message: str | types.Part) -> list[Event]:
        if self.session_id is None:
            session = await self.runner.session_service.create_session(
                app_name="support_agent", user_id="customer"
            )
            self.session_id = session.id
        part = types.Part(text=message) if isinstance(message, str) else message
        new_events = [
            event
            async for event in self.runner.run_async(
                user_id="customer",
                session_id=self.session_id,
                new_message=types.Content(role="user", parts=[part]),
            )
        ]
        self.events.extend(new_events)
        return new_events

    async def confirm(self, accepted: bool) -> list[Event]:
        """Responde ao pedido de confirmação pendente, como o botão da interface."""
        request = self.confirmation_requests()[-1]
        return await self.say(
            types.Part(
                function_response=types.FunctionResponse(
                    id=request.id, name=CONFIRMATION, response={"confirmed": accepted}
                )
            )
        )

    def calls(self) -> list[types.FunctionCall]:
        return [c for e in self.events for c in e.get_function_calls()]

    def tools_called(self) -> list[str]:
        return [c.name for c in self.calls() if c.name != CONFIRMATION]

    def confirmation_requests(self) -> list[types.FunctionCall]:
        return [c for c in self.calls() if c.name == CONFIRMATION]

    def responses_from(self, tool: str) -> list[dict[str, Any]]:
        return [
            r.response for e in self.events for r in e.get_function_responses() if r.name == tool
        ]

    def agent_text(self) -> str:
        return "\n".join(
            part.text
            for e in self.events
            if e.author != "user" and e.content
            for part in e.content.parts or []
            if part.text
        )

    def dump(self) -> str:
        """Todos os eventos da sessão em texto, para procurar o que não devia estar lá."""
        return "\n".join(e.model_dump_json(exclude_none=True) for e in self.events)
