import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from support_agent.access import RequireProxy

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
