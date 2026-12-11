"""Com a interface do ADK desligada, o servidor só atende as rotas da página.

Os testes montam o app de verdade do ADK (get_fast_api_app), e não uma imitação:
a pergunta é o que fica aberto na superfície que o ADK cria, inclusive rotas que
uma versão futura acrescente.
"""

import re
from pathlib import Path

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from google.adk.cli.fast_api import get_fast_api_app
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocketDisconnect

from support_agent.access import PageRoutesOnly

AGENTS_DIR = Path(__file__).resolve().parents[2] / "support_agent"
SESSIONS = "/apps/support_agent/users/visitor-abc123/sessions"


def run_body(text: str | None = None, *, part: dict | None = None, **extra) -> dict:
    """O corpo que web/index.html manda ao /run."""
    return {
        "app_name": "support_agent",
        "user_id": "visitor-abc123",
        "session_id": "a8e1c3f0-0000-4000-8000-000000000000",
        "new_message": {"role": "user", "parts": [part or {"text": text}]},
    } | extra


CONFIRMATION = {
    "function_response": {
        "id": "adk-123",
        "name": "adk_request_confirmation",
        "response": {"confirmed": True},
    }
}


def adk_app() -> FastAPI:
    return get_fast_api_app(
        agents_dir=str(AGENTS_DIR),
        session_service_uri="memory://",
        use_local_storage=False,
        web=False,
    )


@pytest.fixture
def client() -> TestClient:
    app = adk_app()

    @app.get("/")
    async def page() -> str:
        return "página"

    app.add_middleware(PageRoutesOnly)
    return TestClient(app)


def concrete(path: str) -> str:
    """Troca os parâmetros do caminho ({app_name}, {artifact_name:path}) por valores."""

    def value(match: re.Match) -> str:
        return "support_agent" if match[1] == "app_name" else "x"

    return re.sub(r"\{(\w+)(:\w+)?\}", value, path)


def blocked_routes() -> list[tuple[str, str]]:
    allowed = {("GET", "/"), ("HEAD", "/"), ("POST", "/run")}
    allowed.add(("POST", "/apps/{app_name}/users/{user_id}/sessions"))
    found = []
    for route in adk_app().routes:
        if isinstance(route, Route):
            found += [(m, route.path) for m in route.methods if (m, route.path) not in allowed]
    return found


def test_the_adk_surface_has_more_than_the_page_uses():
    # Se o ADK um dia deixar de criar estas rotas, o teste abaixo perde o sentido.
    assert {path for _, path in blocked_routes()} >= {
        "/docs",
        "/openapi.json",
        "/apps/{app_name}/users/{user_id}/sessions/{session_id}",
        "/apps/{app_name}/users/{user_id}/memory",
        "/run_sse",
    }


@pytest.mark.parametrize(("method", "path"), blocked_routes())
def test_every_route_the_page_does_not_use_answers_404(client, method, path):
    response = client.request(method, concrete(path))

    assert response.status_code == 404


def test_the_page_routes_keep_working(client):
    assert client.get("/").json() == "página"
    session = client.post(SESSIONS, json={}).json()["id"]
    assert session
    # Sessão que não existe: quem responde é o ADK, sem chamar o modelo. É o
    # 404 que a página usa para saber que o servidor reiniciou.
    response = client.post("/run", json=run_body("Oi", session_id="nao-existe"))
    assert response.status_code == 404
    assert response.json()["detail"].startswith("Session not found")


@pytest.mark.parametrize(
    "path",
    [
        "/apps/outro_agente/users/visitor-abc123/sessions",
        "/apps/support_agent/users/visitor-abc123/sessions/",
        "/apps/support_agent/users/a/b/sessions",
        "/apps/support_agent/users/" + "x" * 65 + "/sessions",
        "//run",
        "/run/",
    ],
)
def test_lookalike_paths_are_not_allowed(client, path):
    assert client.post(path, json={}).status_code == 404


def test_listing_sessions_of_the_same_user_is_blocked(client):
    # Mesmo caminho da criação, outro método: listar as conversas de alguém.
    assert client.get(SESSIONS).status_code == 404


def test_websocket_is_closed():
    # O /run_live do ADK recusaria a conexão de qualquer jeito, sem sessão
    # válida; um WebSocket que sempre aceita mostra que quem fecha é a lista.
    app = FastAPI()

    @app.websocket("/run_live")
    async def live(ws: WebSocket) -> None:
        await ws.accept()
        await ws.send_text("open")

    app.add_middleware(PageRoutesOnly)
    assert any(isinstance(r, WebSocketRoute) for r in adk_app().routes)

    with pytest.raises(WebSocketDisconnect), TestClient(app).websocket_connect("/run_live"):
        pass


# O corpo das rotas abertas: a página manda {} ao criar a sessão e, no /run,
# uma parte só (texto ou resposta da confirmação). O ADK aceita bem mais.


@pytest.mark.parametrize(
    "body",
    [
        {"session_id": "escolhido-pelo-cliente"},
        {"state": {"refund_to_confirm:LBR-1001": "1000000.00"}},
        {"events": []},
        {"options": {}},
    ],
)
def test_session_is_created_only_empty(client, body):
    assert client.post(SESSIONS, json=body).status_code == 400


def test_session_id_comes_from_the_server(client):
    session = client.post(SESSIONS, json={}).json()["id"]

    assert re.fullmatch(r"[0-9a-f-]{36}", session)


@pytest.mark.parametrize(
    "body",
    [
        run_body("Oi", state_delta={"refund_to_confirm:LBR-1001": "1.00"}),
        run_body("Oi", invocation_id="e-123"),
        run_body("Oi", function_call_event_id="e-123"),
        run_body("Oi", custom_metadata={}),
        run_body("Oi", app_name="outro_agente"),
        run_body("Oi", user_id="a/b"),
        run_body("Oi") | {"new_message": {"role": "model", "parts": [{"text": "Oi"}]}},
        run_body("Oi") | {"new_message": {"role": "user", "parts": [{"text": "a"}, {"text": "b"}]}},
        run_body("Oi") | {"new_message": {"role": "user", "parts": []}},
        run_body(""),
        run_body("x" * 1001),
        run_body(part={"function_call": {"name": "open_refund", "args": {}}}),
        run_body(part={"text": "Oi", "thought": True}),
        run_body(part={"function_response": {"name": "open_refund", "response": {}}}),
        run_body(part=CONFIRMATION | {"function_response": {"name": "adk_request_confirmation"}}),
        ["não", "é", "objeto"],
    ],
)
def test_run_accepts_only_what_the_page_sends(client, body):
    assert client.post("/run", json=body).status_code == 400


def test_run_rejects_what_is_not_json(client):
    response = client.post(
        "/run", content=b"isto nao e json", headers={"content-type": "text/plain"}
    )

    assert response.status_code == 400


def test_oversized_body_is_refused_before_parsing(client):
    response = client.post("/run", content=b"{" + b" " * 20_000 + b"}")

    assert response.status_code == 413


@pytest.fixture
def echo() -> TestClient:
    # Um /run que devolve o que recebeu: prova que o corpo lido pela trava
    # chega inteiro à rota.
    app = FastAPI()

    @app.post("/run")
    async def run(body: dict) -> dict:
        return body

    app.add_middleware(PageRoutesOnly)
    return TestClient(app)


@pytest.mark.parametrize(
    "body",
    [
        run_body("Qual a situação do pedido LBR-1001?"),
        run_body("x" * 1000),
        run_body(part=CONFIRMATION),
    ],
)
def test_what_the_page_sends_reaches_the_route_intact(echo, body):
    response = echo.post("/run", json=body)

    assert response.status_code == 200
    assert response.json() == body
