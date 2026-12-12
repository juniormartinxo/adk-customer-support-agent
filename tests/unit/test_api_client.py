"""Cliente HTTP com falhas simuladas.

A rede é um httpx.MockTransport que segue um roteiro; o relógio e o sorteio do
jitter são injetados. Nenhum teste dorme de verdade.
"""

from datetime import date
from decimal import Decimal

import httpx
import pytest

from api_mock.main import create_app
from support_agent.api_client import (
    ApiClient,
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    InvalidResponseError,
    NotFoundError,
    UnavailableError,
)

ORDER = {"order_id": "LBR-1001", "status": "delivered"}


class Script:
    """Responde cada requisição com o próximo item: Response ou exceção."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def client(script, *, max_attempts=3, rand=lambda: 1.0, **options):
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    api = ApiClient(
        "http://api.teste",
        "token-de-teste",
        timeout_s=2.5,
        max_attempts=max_attempts,
        transport=httpx.MockTransport(script),
        sleep=sleep,
        rand=rand,
        **options,
    )
    return api, waits


def ok(body=ORDER, status=200):
    return httpx.Response(status, json=body)


# --- caminho feliz ----------------------------------------------------------


async def test_sends_bearer_token_and_returns_json():
    script = Script(ok())
    api, waits = client(script)

    assert await api.get_order("LBR-1001") == ORDER

    request = script.requests[0]
    assert request.headers["Authorization"] == "Bearer token-de-teste"
    assert request.url.path == "/orders/LBR-1001"
    assert waits == []


async def test_every_request_has_an_explicit_timeout():
    script = Script(ok())
    api, _ = client(script)

    await api.get_order("LBR-1001")

    assert script.requests[0].extensions["timeout"] == {
        "connect": 2.5,
        "read": 2.5,
        "write": 2.5,
        "pool": 2.5,
    }


async def test_order_id_cannot_become_another_path():
    script = Script(ok())
    api, _ = client(script)

    await api.get_order("../admin")

    assert script.requests[0].url.raw_path == b"/orders/..%2Fadmin"


# --- nova tentativa só para falha transitória -------------------------------


@pytest.mark.parametrize("status", [500, 502, 503, 504])
async def test_5xx_is_retried_until_success(status):
    script = Script(httpx.Response(status), httpx.Response(status), ok())
    api, waits = client(script)

    assert await api.get_order("LBR-1001") == ORDER
    assert len(script.requests) == 3
    # Com o sorteio fixo em 1.0, as esperas são o máximo de cada degrau: base e 2x base.
    assert waits == [0.2, 0.4]


async def test_timeout_and_network_error_are_retried():
    script = Script(httpx.ReadTimeout("lento"), httpx.ConnectError("recusou"), ok())
    api, waits = client(script)

    assert await api.get_order("LBR-1001") == ORDER
    assert len(waits) == 2


async def test_429_honors_retry_after():
    script = Script(httpx.Response(429, headers={"Retry-After": "2"}), ok())
    api, waits = client(script)

    await api.get_order("LBR-1001")

    assert waits == [2.0]


async def test_huge_retry_after_is_capped():
    script = Script(httpx.Response(429, headers={"Retry-After": "3600"}), ok())
    api, waits = client(script)

    await api.get_order("LBR-1001")

    assert waits == [5.0]


async def test_jitter_draws_between_zero_and_the_step_maximum():
    script = Script(httpx.Response(503), httpx.Response(503), ok())
    api, waits = client(script, rand=lambda: 0.5)

    await api.get_order("LBR-1001")

    assert waits == [0.1, 0.2]


async def test_exponential_backoff_never_exceeds_the_cap():
    script = Script(*[httpx.Response(503)] * 7, ok())
    api, waits = client(script, max_attempts=8, backoff_cap_s=1.0)

    await api.get_order("LBR-1001")

    assert waits == [0.2, 0.4, 0.8, 1.0, 1.0, 1.0, 1.0]


async def test_gives_up_at_max_attempts_with_typed_error():
    script = Script(httpx.Response(503), httpx.ReadTimeout("lento"), httpx.Response(503))
    api, waits = client(script, max_attempts=3)

    with pytest.raises(UnavailableError) as info:
        await api.get_order("LBR-1001")

    assert len(script.requests) == 3
    assert len(waits) == 2  # não dorme depois da última tentativa
    assert info.value.attempts == 3
    assert info.value.code == "unavailable"
    assert info.value.transient is True


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, AuthenticationError),
        (403, AuthenticationError),
        (404, NotFoundError),
        (409, ConflictError),
        (400, InvalidRequestError),
        (422, InvalidRequestError),
    ],
)
async def test_client_error_is_not_retried(status, error):
    script = Script(httpx.Response(status, json={"detail": "motivo dado pela API"}))
    api, waits = client(script)

    with pytest.raises(error) as info:
        await api.get_order("LBR-1001")

    assert len(script.requests) == 1
    assert waits == []
    assert info.value.status_http == status
    assert "motivo dado pela API" in info.value.message
    assert info.value.transient is False


async def test_non_json_response_becomes_typed_error():
    script = Script(httpx.Response(200, text="<html>manutenção</html>"))
    api, _ = client(script)

    with pytest.raises(InvalidResponseError):
        await api.get_order("LBR-1001")


async def test_long_api_detail_is_truncated():
    script = Script(httpx.Response(400, json={"detail": "x" * 5000}))
    api, _ = client(script)

    with pytest.raises(InvalidRequestError) as info:
        await api.get_order("LBR-1001")

    assert len(info.value.message) < 300


# --- reembolso e idempotência -----------------------------------------------


async def test_refund_reuses_the_same_key_on_every_attempt():
    script = Script(httpx.Response(503), httpx.ReadTimeout("lento"), ok({"refund_id": "R1"}))
    api, _ = client(script)

    await api.open_refund("LBR-1001", "atraso", Decimal("89.90"), "chave-1")

    assert [r.headers["Idempotency-Key"] for r in script.requests] == ["chave-1"] * 3
    assert script.requests[0].content == (
        b'{"order_id":"LBR-1001","reason":"atraso","amount":"89.90"}'
    )


async def test_refund_without_key_never_leaves_the_client():
    script = Script()
    api, _ = client(script)

    with pytest.raises(ValueError, match="idempotency key"):
        await api.open_refund("LBR-1001", "atraso", Decimal("89.90"), "")

    assert script.requests == []


class ResponseLostOnFirstAttempt(httpx.AsyncBaseTransport):
    """Entrega a requisição à API mock, mas "perde" a primeira resposta.

    É o caso que a chave de idempotência resolve: o servidor gravou, o cliente
    não ficou sabendo e tenta de novo.
    """

    def __init__(self, app):
        self._api = httpx.ASGITransport(app=app)
        self.delivered = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self._api.handle_async_request(request)
        self.delivered += 1
        if self.delivered == 1:
            await response.aclose()
            raise httpx.ReadTimeout("resposta perdida", request=request)
        return response


async def test_response_lost_after_write_does_not_duplicate_the_refund():
    app = create_app(token="token-de-teste", today=lambda: date(2026, 12, 11))
    transport = ResponseLostOnFirstAttempt(app)

    async def sleep(_: float) -> None:
        return None

    api = ApiClient(
        "http://api.teste",
        "token-de-teste",
        customer_id="CLI-0001",
        timeout_s=2,
        max_attempts=3,
        transport=transport,
        sleep=sleep,
    )

    refund = await api.open_refund("LBR-1001", "atraso", Decimal("89.90"), "chave-1")

    assert transport.delivered == 2  # a API recebeu o POST duas vezes
    order = await api.get_order("LBR-1001")
    assert order["refund_id"] == refund["refund_id"] == "RMB-0002"


async def test_customer_goes_in_a_header_on_every_call():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("x-customer-id"))
        return httpx.Response(200, json={"order_id": "LBR-1001", "refund_id": "RMB-9"})

    api = ApiClient(
        "http://api.teste",
        "t",
        customer_id="CLI-0001",
        timeout_s=2,
        max_attempts=1,
        transport=httpx.MockTransport(handler),
    )
    await api.get_order("LBR-1001")
    await api.open_refund("LBR-1001", "atraso", Decimal("1.00"), "k")

    assert seen == ["CLI-0001", "CLI-0001"]
