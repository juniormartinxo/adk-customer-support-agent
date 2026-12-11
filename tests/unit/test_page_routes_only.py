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
    # Sem chave do modelo nem mensagem válida, /run responde 422, e não 404:
    # a requisição passou pela lista e chegou ao ADK.
    assert client.post("/run", json={}).status_code == 422
    assert session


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
