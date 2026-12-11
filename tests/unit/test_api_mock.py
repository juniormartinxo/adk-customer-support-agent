from datetime import date

import pytest
from fastapi.testclient import TestClient

from api_mock.main import criar_app

TOKEN = "token-de-teste"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
HOJE = date(2026, 12, 11)


@pytest.fixture
def api(monkeypatch):
    for nome in ("MOCK_TAXA_5XX", "MOCK_TAXA_429", "MOCK_TAXA_TIMEOUT"):
        monkeypatch.delenv(nome, raising=False)
    return TestClient(criar_app(token=TOKEN, hoje=lambda: HOJE))


def reembolso(pedido_id="LBR-1001", valor="89.90", motivo="atraso"):
    return {"pedido_id": pedido_id, "motivo": motivo, "valor": valor}


# --- autenticação -----------------------------------------------------------


@pytest.mark.parametrize(
    "cabecalhos",
    [{}, {"Authorization": "Bearer errado"}, {"Authorization": f"Basic {TOKEN}"}],
)
def test_sem_bearer_token_valido_responde_401(api, cabecalhos):
    assert api.get("/pedidos/LBR-1001", headers=cabecalhos).status_code == 401


def test_healthz_nao_pede_token(api):
    assert api.get("/healthz").json() == {"status": "ok"}


def test_subir_sem_token_configurado_falha(monkeypatch):
    monkeypatch.delenv("API_TOKEN", raising=False)

    with pytest.raises(RuntimeError, match="API_TOKEN"):
        criar_app()


# --- pedidos ----------------------------------------------------------------


def test_consulta_pedido_com_datas_relativas_a_hoje(api):
    pedido = api.get("/pedidos/LBR-1001", headers=AUTH).json()

    assert pedido["status"] == "entregue"
    assert pedido["data_entrega"] == "2026-12-08"
    assert pedido["valor_frete"] == "89.90"
    assert pedido["destinatario"]["cpf"] == "111.444.777-35"


def test_pedido_inexistente_responde_404(api):
    assert api.get("/pedidos/LBR-9999", headers=AUTH).status_code == 404


# --- reembolsos e idempotência ----------------------------------------------


def test_reembolso_sem_chave_de_idempotencia_e_recusado(api):
    assert api.post("/reembolsos", json=reembolso(), headers=AUTH).status_code == 400


def test_abre_reembolso_e_o_pedido_passa_a_mostrar(api):
    resposta = api.post("/reembolsos", json=reembolso(), headers=AUTH | {"Idempotency-Key": "k1"})

    assert resposta.status_code == 201
    corpo = resposta.json()
    assert corpo["valor"] == "89.90"
    assert (
        api.get("/pedidos/LBR-1001", headers=AUTH).json()["reembolso_id"] == corpo["reembolso_id"]
    )


def test_mesma_chave_devolve_o_mesmo_reembolso_sem_duplicar(api):
    cabecalhos = AUTH | {"Idempotency-Key": "k1"}

    primeira = api.post("/reembolsos", json=reembolso(), headers=cabecalhos)
    segunda = api.post("/reembolsos", json=reembolso(), headers=cabecalhos)

    assert segunda.status_code == 200
    assert segunda.headers["Idempotent-Replay"] == "true"
    assert segunda.json() == primeira.json()


def test_mesma_chave_com_outro_conteudo_e_recusada(api):
    cabecalhos = AUTH | {"Idempotency-Key": "k1"}
    api.post("/reembolsos", json=reembolso(), headers=cabecalhos)

    outra = api.post("/reembolsos", json=reembolso(valor="999.00"), headers=cabecalhos)

    assert outra.status_code == 422


def test_segundo_reembolso_do_mesmo_pedido_com_outra_chave_da_conflito(api):
    api.post("/reembolsos", json=reembolso(), headers=AUTH | {"Idempotency-Key": "k1"})

    outra = api.post("/reembolsos", json=reembolso(), headers=AUTH | {"Idempotency-Key": "k2"})

    assert outra.status_code == 409


def test_pedido_que_ja_veio_reembolsado_da_conflito(api):
    resposta = api.post(
        "/reembolsos",
        json=reembolso(pedido_id="LBR-1007", valor="1010.00"),
        headers=AUTH | {"Idempotency-Key": "k1"},
    )

    assert resposta.status_code == 409


@pytest.mark.parametrize("valor", ["0", "-5.00", "10.999", "muito"])
def test_valor_invalido_e_recusado(api, valor):
    resposta = api.post(
        "/reembolsos", json=reembolso(valor=valor), headers=AUTH | {"Idempotency-Key": "k1"}
    )

    assert resposta.status_code == 422


# --- falhas simuladas -------------------------------------------------------


def test_taxa_de_5xx_em_100_por_cento_sempre_responde_503(api, monkeypatch):
    monkeypatch.setenv("MOCK_TAXA_5XX", "1")

    assert api.get("/pedidos/LBR-1001", headers=AUTH).status_code == 503


def test_taxa_de_429_responde_com_retry_after(api, monkeypatch):
    monkeypatch.setenv("MOCK_TAXA_429", "1")

    resposta = api.get("/pedidos/LBR-1001", headers=AUTH)

    assert resposta.status_code == 429
    assert resposta.headers["Retry-After"] == "1"


def test_timeout_simulado_grava_antes_de_segurar_a_resposta(api, monkeypatch):
    monkeypatch.setenv("MOCK_TAXA_TIMEOUT", "1")
    monkeypatch.setenv("MOCK_ATRASO_TIMEOUT_S", "0.01")

    resposta = api.post("/reembolsos", json=reembolso(), headers=AUTH | {"Idempotency-Key": "k1"})

    assert resposta.status_code == 201


def test_healthz_fica_fora_das_falhas_simuladas(api, monkeypatch):
    monkeypatch.setenv("MOCK_TAXA_5XX", "1")

    assert api.get("/healthz").status_code == 200


# --- dados separados por conversa (demonstração pública) ---------------------

CONVERSA_A = AUTH | {"X-Correlation-ID": "conversa-a"}
CONVERSA_B = AUTH | {"X-Correlation-ID": "conversa-b"}


def test_por_padrao_o_reembolso_de_uma_conversa_vale_para_todas(api):
    api.post("/reembolsos", json=reembolso(), headers=CONVERSA_A | {"Idempotency-Key": "k1"})

    assert api.get("/pedidos/LBR-1001", headers=CONVERSA_B).json()["reembolso_id"] == "RMB-0002"


def test_com_dados_por_conversa_cada_conversa_ve_a_propria_copia(api, monkeypatch):
    monkeypatch.setenv("MOCK_DADOS_POR_CONVERSA", "true")

    api.post("/reembolsos", json=reembolso(), headers=CONVERSA_A | {"Idempotency-Key": "k1"})

    # Na mesma conversa o reembolso continua lá, e um segundo é recusado.
    assert api.get("/pedidos/LBR-1001", headers=CONVERSA_A).json()["reembolso_id"] == "RMB-0002"
    segundo = api.post(
        "/reembolsos", json=reembolso(), headers=CONVERSA_A | {"Idempotency-Key": "k2"}
    )
    assert segundo.status_code == 409

    # Outra conversa começa do estado inicial.
    assert api.get("/pedidos/LBR-1001", headers=CONVERSA_B).json()["reembolso_id"] is None
    novo = api.post("/reembolsos", json=reembolso(), headers=CONVERSA_B | {"Idempotency-Key": "k3"})
    assert novo.status_code == 201


def test_a_api_guarda_um_numero_limitado_de_conversas(api, monkeypatch):
    monkeypatch.setenv("MOCK_DADOS_POR_CONVERSA", "true")
    monkeypatch.setattr("api_mock.main.LIMITE_DE_CONVERSAS", 2)
    api.post("/reembolsos", json=reembolso(), headers=CONVERSA_A | {"Idempotency-Key": "k1"})

    for outra in ("conversa-b", "conversa-c"):
        api.get("/pedidos/LBR-1001", headers=AUTH | {"X-Correlation-ID": outra})

    # A conversa mais antiga foi descartada: volta ao estado inicial.
    assert api.get("/pedidos/LBR-1001", headers=CONVERSA_A).json()["reembolso_id"] is None
