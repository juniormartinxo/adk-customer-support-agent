import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from support_agent.config import ConfigError, load_server_settings
from support_agent.limits import UsageBudget


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


def client_with(
    clock: Clock, per_minute: int, per_day: int, per_visitor: tuple[int, int] | None = None
) -> TestClient:
    app = FastAPI()

    @app.get("/")
    async def page() -> str:
        return "página"

    @app.post("/run")
    async def run() -> str:
        return "chamou o modelo"

    app.add_middleware(
        UsageBudget, per_minute=per_minute, per_day=per_day, per_visitor=per_visitor, clock=clock
    )
    return TestClient(app)


def test_requests_within_the_budget_pass(clock):
    client = client_with(clock, per_minute=3, per_day=100)

    assert [client.post("/run").status_code for _ in range(3)] == [200, 200, 200]


def test_over_the_minute_budget_answers_429_until_the_window_moves(clock):
    client = client_with(clock, per_minute=3, per_day=100)
    for _ in range(3):
        client.post("/run")

    refused = client.post("/run")
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) == 60
    assert "limite" in refused.text

    clock.now += 61
    assert client.post("/run").status_code == 200


def test_the_day_budget_holds_even_when_spread_over_minutes(clock):
    client = client_with(clock, per_minute=3, per_day=5)
    for _ in range(5):
        assert client.post("/run").status_code == 200
        clock.now += 30

    assert client.post("/run").status_code == 429
    clock.now += 24 * 3600
    assert client.post("/run").status_code == 200


def test_refused_requests_do_not_count(clock):
    # Quem insiste depois do limite não empurra a janela para a frente.
    client = client_with(clock, per_minute=2, per_day=100)
    client.post("/run")
    client.post("/run")
    for _ in range(10):
        client.post("/run")

    clock.now += 61
    assert client.post("/run").status_code == 200


def test_opening_the_page_does_not_spend_the_budget(clock):
    # Só POST gasta: abrir a página não chama o modelo.
    client = client_with(clock, per_minute=1, per_day=1)
    for _ in range(5):
        assert client.get("/").status_code == 200
    assert client.post("/run").status_code == 200


def test_budget_defaults_and_validation():
    settings = load_server_settings({})
    assert settings.requests_per_minute == 20
    assert settings.requests_per_day == 300
    assert settings.requests_per_visitor_per_minute == 10
    assert settings.requests_per_visitor_per_day == 60
    assert settings.max_model_calls_per_message == 8

    with pytest.raises(ConfigError, match="API_REQUESTS_PER_DAY"):
        load_server_settings({"API_REQUESTS_PER_DAY": "0"})


def visitor(ip: str) -> dict[str, str]:
    return {"X-Visitor-IP": ip}


def test_one_visitor_over_the_limit_does_not_block_the_others(clock):
    client = client_with(clock, per_minute=100, per_day=1000, per_visitor=(2, 50))
    client.post("/run", headers=visitor("200.1.1.1"))
    client.post("/run", headers=visitor("200.1.1.1"))

    assert client.post("/run", headers=visitor("200.1.1.1")).status_code == 429
    assert client.post("/run", headers=visitor("189.2.2.2")).status_code == 200


def test_visitor_day_limit(clock):
    client = client_with(clock, per_minute=100, per_day=1000, per_visitor=(10, 3))
    for _ in range(3):
        assert client.post("/run", headers=visitor("200.1.1.1")).status_code == 200
        clock.now += 61

    assert client.post("/run", headers=visitor("200.1.1.1")).status_code == 429


def test_without_trusted_visitor_only_the_global_budget_applies(clock):
    # Sem o Worker na frente, o cabeçalho de IP é escrito por quem chama: o
    # limite por visitante fica desligado (per_visitor=None) e o cabeçalho é ignorado.
    client = client_with(clock, per_minute=3, per_day=100)

    statuses = [client.post("/run", headers=visitor(f"200.1.1.{n}")).status_code for n in range(4)]
    assert statuses == [200, 200, 200, 429]


def test_visitor_limit_does_not_spend_the_global_budget_when_refused(clock):
    client = client_with(clock, per_minute=3, per_day=100, per_visitor=(1, 50))
    client.post("/run", headers=visitor("200.1.1.1"))
    for _ in range(5):
        client.post("/run", headers=visitor("200.1.1.1"))

    assert client.post("/run", headers=visitor("189.2.2.2")).status_code == 200
    assert client.post("/run", headers=visitor("177.3.3.3")).status_code == 200


def test_ipv6_visitor_is_counted_by_its_64_block(clock):
    # Quem tem IPv6 recebe um bloco /64 inteiro e troca de endereço à vontade:
    # contar por endereço deixaria a pessoa escapar do limite.
    client = client_with(clock, per_minute=100, per_day=1000, per_visitor=(2, 50))
    client.post("/run", headers=visitor("2804:14c:1:2::1"))
    client.post("/run", headers=visitor("2804:14c:1:2:aaaa::9"))

    assert client.post("/run", headers=visitor("2804:14c:1:2:ffff:1:2:3")).status_code == 429
    assert client.post("/run", headers=visitor("2804:14c:1:3::1")).status_code == 200
