from datetime import date

import pytest
from fastapi.testclient import TestClient

from api_mock.main import create_app

TOKEN = "token-de-teste"
# Toda chamada diz de qual cliente é: os pedidos de exemplo são de CLI-0001.
AUTH = {"Authorization": f"Bearer {TOKEN}", "X-Customer-Id": "CLI-0001"}
OTHER_CUSTOMER = {"Authorization": f"Bearer {TOKEN}", "X-Customer-Id": "CLI-0002"}
TODAY = date(2026, 12, 11)


@pytest.fixture
def api(monkeypatch):
    for name in ("MOCK_5XX_RATE", "MOCK_429_RATE", "MOCK_TIMEOUT_RATE"):
        monkeypatch.delenv(name, raising=False)
    return TestClient(create_app(token=TOKEN, today=lambda: TODAY))


def refund(order_id="LBR-1001", amount="89.90", reason="atraso"):
    return {"order_id": order_id, "reason": reason, "amount": amount}


# --- autenticação -----------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer errado"}, {"Authorization": f"Basic {TOKEN}"}],
)
def test_missing_or_invalid_bearer_token_returns_401(api, headers):
    assert api.get("/orders/LBR-1001", headers=headers).status_code == 401


def test_healthz_needs_no_token(api):
    assert api.get("/healthz").json() == {"status": "ok"}


def test_startup_without_configured_token_fails(monkeypatch):
    monkeypatch.delenv("API_TOKEN", raising=False)

    with pytest.raises(RuntimeError, match="API_TOKEN"):
        create_app()


# --- pedidos ----------------------------------------------------------------


def test_order_lookup_has_dates_relative_to_today(api):
    order = api.get("/orders/LBR-1001", headers=AUTH).json()

    assert order["status"] == "delivered"
    assert order["delivery_date"] == "2026-12-08"
    assert order["shipping_cost"] == "89.90"
    assert order["recipient"]["cpf"] == "111.444.777-35"


def test_unknown_order_returns_404(api):
    assert api.get("/orders/LBR-9999", headers=AUTH).status_code == 404


# --- reembolsos e idempotência ----------------------------------------------


def test_refund_without_idempotency_key_is_rejected(api):
    assert api.post("/refunds", json=refund(), headers=AUTH).status_code == 400


def test_opening_a_refund_shows_it_on_the_order(api):
    response = api.post("/refunds", json=refund(), headers=AUTH | {"Idempotency-Key": "k1"})

    assert response.status_code == 201
    body = response.json()
    assert body["amount"] == "89.90"
    assert api.get("/orders/LBR-1001", headers=AUTH).json()["refund_id"] == body["refund_id"]


def test_same_key_returns_same_refund_without_duplicating(api):
    headers = AUTH | {"Idempotency-Key": "k1"}

    first = api.post("/refunds", json=refund(), headers=headers)
    second = api.post("/refunds", json=refund(), headers=headers)

    assert second.status_code == 200
    assert second.headers["Idempotent-Replay"] == "true"
    assert second.json() == first.json()


def test_same_key_with_different_content_is_rejected(api):
    headers = AUTH | {"Idempotency-Key": "k1"}
    api.post("/refunds", json=refund(), headers=headers)

    other = api.post("/refunds", json=refund(amount="999.00"), headers=headers)

    assert other.status_code == 422


def test_second_refund_for_same_order_with_another_key_conflicts(api):
    api.post("/refunds", json=refund(), headers=AUTH | {"Idempotency-Key": "k1"})

    other = api.post("/refunds", json=refund(), headers=AUTH | {"Idempotency-Key": "k2"})

    assert other.status_code == 409


def test_already_refunded_order_conflicts(api):
    response = api.post(
        "/refunds",
        json=refund(order_id="LBR-1007", amount="1010.00"),
        headers=AUTH | {"Idempotency-Key": "k1"},
    )

    assert response.status_code == 409


@pytest.mark.parametrize("amount", ["0", "-5.00", "10.999", "muito"])
def test_invalid_amount_is_rejected(api, amount):
    response = api.post(
        "/refunds", json=refund(amount=amount), headers=AUTH | {"Idempotency-Key": "k1"}
    )

    assert response.status_code == 422


# --- falhas simuladas -------------------------------------------------------


def test_5xx_rate_at_100_percent_always_returns_503(api, monkeypatch):
    monkeypatch.setenv("MOCK_5XX_RATE", "1")

    assert api.get("/orders/LBR-1001", headers=AUTH).status_code == 503


def test_429_rate_returns_retry_after(api, monkeypatch):
    monkeypatch.setenv("MOCK_429_RATE", "1")

    response = api.get("/orders/LBR-1001", headers=AUTH)

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "1"


def test_simulated_timeout_writes_before_holding_the_response(api, monkeypatch):
    monkeypatch.setenv("MOCK_TIMEOUT_RATE", "1")
    monkeypatch.setenv("MOCK_TIMEOUT_DELAY_S", "0.01")

    response = api.post("/refunds", json=refund(), headers=AUTH | {"Idempotency-Key": "k1"})

    assert response.status_code == 201


def test_healthz_is_exempt_from_simulated_failures(api, monkeypatch):
    monkeypatch.setenv("MOCK_5XX_RATE", "1")

    assert api.get("/healthz").status_code == 200


# --- dados separados por conversa (demonstração pública) ---------------------

CONVERSATION_A = AUTH | {"X-Correlation-ID": "conversa-a"}
CONVERSATION_B = AUTH | {"X-Correlation-ID": "conversa-b"}


def test_by_default_a_refund_is_visible_to_every_conversation(api):
    api.post("/refunds", json=refund(), headers=CONVERSATION_A | {"Idempotency-Key": "k1"})

    assert api.get("/orders/LBR-1001", headers=CONVERSATION_B).json()["refund_id"] == "RMB-0002"


def test_with_data_per_conversation_each_one_sees_its_own_copy(api, monkeypatch):
    monkeypatch.setenv("MOCK_DATA_PER_CONVERSATION", "true")

    api.post("/refunds", json=refund(), headers=CONVERSATION_A | {"Idempotency-Key": "k1"})

    # Na mesma conversa o reembolso continua lá, e um segundo é recusado.
    assert api.get("/orders/LBR-1001", headers=CONVERSATION_A).json()["refund_id"] == "RMB-0002"
    second = api.post("/refunds", json=refund(), headers=CONVERSATION_A | {"Idempotency-Key": "k2"})
    assert second.status_code == 409

    # Outra conversa começa do estado inicial.
    assert api.get("/orders/LBR-1001", headers=CONVERSATION_B).json()["refund_id"] is None
    new = api.post("/refunds", json=refund(), headers=CONVERSATION_B | {"Idempotency-Key": "k3"})
    assert new.status_code == 201


def test_api_keeps_a_bounded_number_of_conversations(api, monkeypatch):
    monkeypatch.setenv("MOCK_DATA_PER_CONVERSATION", "true")
    monkeypatch.setattr("api_mock.main.MAX_CONVERSATIONS", 2)
    api.post("/refunds", json=refund(), headers=CONVERSATION_A | {"Idempotency-Key": "k1"})

    for other in ("conversa-b", "conversa-c"):
        api.get("/orders/LBR-1001", headers=AUTH | {"X-Correlation-ID": other})

    # A conversa mais antiga foi descartada: volta ao estado inicial.
    assert api.get("/orders/LBR-1001", headers=CONVERSATION_A).json()["refund_id"] is None


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_api_does_not_describe_itself_to_strangers(api, path):
    # O endereço da API mock é público. Sem token, só /healthz responde.
    assert api.get(path).status_code == 404


# --- dono do pedido ---------------------------------------------------------


def test_order_without_customer_is_refused(api):
    response = api.get("/orders/LBR-1001", headers={"Authorization": f"Bearer {TOKEN}"})

    assert response.status_code == 400


def test_order_of_another_customer_looks_like_it_does_not_exist(api):
    # Mesma resposta de um pedido inexistente: quem tenta não descobre que o
    # código existe.
    theirs = api.get("/orders/LBR-2001", headers=AUTH)
    missing = api.get("/orders/LBR-9999", headers=AUTH)

    assert theirs.status_code == missing.status_code == 404
    assert theirs.json() == missing.json()


def test_each_customer_sees_their_own_orders(api):
    assert api.get("/orders/LBR-2001", headers=OTHER_CUSTOMER).json()["order_id"] == "LBR-2001"
    assert api.get("/orders/LBR-1001", headers=OTHER_CUSTOMER).status_code == 404


def test_refund_of_another_customers_order_is_refused_and_not_recorded(api):
    response = api.post(
        "/refunds", json=refund("LBR-2001", "50.00"), headers=AUTH | {"Idempotency-Key": "k1"}
    )

    assert response.status_code == 404
    assert api.get("/orders/LBR-2001", headers=OTHER_CUSTOMER).json()["refund_id"] is None
