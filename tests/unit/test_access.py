import base64

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from support_agent.access import RequirePassword, RequireProxy

PASSWORD = "senha-de-teste-longa"


def basic(password: str, username: str = "qualquer") -> dict[str, str]:
    return {
        "Authorization": "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
    }


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()

    @app.get("/")
    async def page() -> str:
        return "página"

    @app.post("/run")
    async def run() -> list[str]:
        return ["chamou o modelo"]

    @app.websocket("/run_live")
    async def live(ws: WebSocket) -> None:
        await ws.accept()
        await ws.send_text("open")
        await ws.close()

    app.add_middleware(RequirePassword, password=PASSWORD)
    return TestClient(app)


def test_page_asks_for_credentials_without_password(client):
    response = client.get("/")

    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Basic ")
    assert "página" not in response.text


def test_agent_api_is_also_closed(client):
    # É a rota que gasta a cota do modelo: travar só a página não protegeria nada.
    assert client.post("/run").status_code == 401
    assert client.post("/run", headers=basic("errada")).status_code == 401


def test_everything_responds_with_the_right_password(client):
    assert client.get("/", headers=basic(PASSWORD)).status_code == 200
    assert client.post("/run", headers=basic(PASSWORD)).json() == ["chamou o modelo"]


def test_username_does_not_matter(client):
    assert client.get("/", headers=basic(PASSWORD, username="outra pessoa")).status_code == 200


@pytest.mark.parametrize(
    "header",
    [
        "Basic",
        "Basic !!!isto nao e base64!!!",
        "Basic " + base64.b64encode(b"sem-dois-pontos").decode(),
        "Basic " + base64.b64encode(f"{PASSWORD}:".encode()).decode(),
        f"Bearer {PASSWORD}",
        PASSWORD,
    ],
)
def test_malformed_header_is_rejected_without_internal_error(client, header):
    assert client.get("/", headers={"Authorization": header}).status_code == 401


def test_websocket_without_password_is_rejected(client):
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/run_live"):
        pass


def test_websocket_with_password_opens(client):
    with client.websocket_connect("/run_live", headers=basic(PASSWORD)) as ws:
        assert ws.receive_text() == "open"


def test_empty_password_is_not_accepted_as_configuration():
    with pytest.raises(ValueError):
        RequirePassword(FastAPI(), password="")


# Só pelo Worker: o endereço run.app é público, e quem o chamava direto
# escolhia o IP que ia para o log.

PROXY_SECRET = "segredo-do-worker-longo"


@pytest.fixture
def behind_proxy() -> TestClient:
    app = FastAPI()

    @app.get("/")
    async def page() -> str:
        return "página"

    @app.websocket("/run_live")
    async def live(ws: WebSocket) -> None:
        await ws.accept()
        await ws.send_text("open")
        await ws.close()

    app.add_middleware(RequireProxy, secret=PROXY_SECRET)
    return TestClient(app)


@pytest.mark.parametrize("headers", [{}, {"X-Proxy-Secret": "errado"}, {"X-Proxy-Secret": ""}])
def test_direct_calls_without_the_proxy_secret_are_refused(behind_proxy, headers):
    response = behind_proxy.get("/", headers=headers)

    assert response.status_code == 403
    assert "página" not in response.text


def test_calls_through_the_proxy_pass(behind_proxy):
    assert behind_proxy.get("/", headers={"X-Proxy-Secret": PROXY_SECRET}).json() == "página"


def test_websocket_without_the_proxy_secret_is_refused(behind_proxy):
    with pytest.raises(WebSocketDisconnect), behind_proxy.websocket_connect("/run_live"):
        pass


def test_empty_proxy_secret_is_not_accepted_as_configuration():
    with pytest.raises(ValueError):
        RequireProxy(FastAPI(), secret="")
