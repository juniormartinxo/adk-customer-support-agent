import base64

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from atendimento.acesso import ExigirSenha

SENHA = "senha-de-teste-longa"


def basic(senha: str, usuario: str = "qualquer") -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{usuario}:{senha}".encode()).decode()}


@pytest.fixture
def cliente() -> TestClient:
    app = FastAPI()

    @app.get("/")
    async def pagina() -> str:
        return "página"

    @app.post("/run")
    async def run() -> list[str]:
        return ["chamou o modelo"]

    @app.websocket("/run_live")
    async def ao_vivo(ws: WebSocket) -> None:
        await ws.accept()
        await ws.send_text("aberto")
        await ws.close()

    app.add_middleware(ExigirSenha, senha=SENHA)
    return TestClient(app)


def test_sem_senha_a_pagina_pede_credencial(cliente):
    resposta = cliente.get("/")

    assert resposta.status_code == 401
    assert resposta.headers["www-authenticate"].startswith("Basic ")
    assert "página" not in resposta.text


def test_a_api_do_agente_tambem_fica_fechada(cliente):
    # É a rota que gasta a cota do modelo: travar só a página não protegeria nada.
    assert cliente.post("/run").status_code == 401
    assert cliente.post("/run", headers=basic("errada")).status_code == 401


def test_com_a_senha_certa_tudo_responde(cliente):
    assert cliente.get("/", headers=basic(SENHA)).status_code == 200
    assert cliente.post("/run", headers=basic(SENHA)).json() == ["chamou o modelo"]


def test_o_nome_de_usuario_nao_importa(cliente):
    assert cliente.get("/", headers=basic(SENHA, usuario="outra pessoa")).status_code == 200


@pytest.mark.parametrize(
    "cabecalho",
    [
        "Basic",
        "Basic !!!isto nao e base64!!!",
        "Basic " + base64.b64encode(b"sem-dois-pontos").decode(),
        "Basic " + base64.b64encode(f"{SENHA}:".encode()).decode(),
        f"Bearer {SENHA}",
        SENHA,
    ],
)
def test_cabecalho_malformado_e_recusado_sem_erro_interno(cliente, cabecalho):
    assert cliente.get("/", headers={"Authorization": cabecalho}).status_code == 401


def test_websocket_sem_senha_e_recusado(cliente):
    with pytest.raises(WebSocketDisconnect), cliente.websocket_connect("/run_live"):
        pass


def test_websocket_com_senha_abre(cliente):
    with cliente.websocket_connect("/run_live", headers=basic(SENHA)) as ws:
        assert ws.receive_text() == "aberto"


def test_senha_vazia_nao_e_aceita_como_configuracao():
    with pytest.raises(ValueError):
        ExigirSenha(FastAPI(), senha="")
