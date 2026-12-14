"""Página de entrada e sessão de acesso por cookie assinado (decisão 51).

"Sessão de acesso" é o cookie que prova que alguém digitou a senha. Não é a
sessão de conversa do ADK.
"""

import base64
import hashlib
import re
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from google.adk.cli.fast_api import get_fast_api_app
from starlette.websockets import WebSocketDisconnect

from support_agent.access import install_access_controls
from support_agent.config import ServerSettings
from support_agent.login import (
    ACCESS_TTL_S,
    COOKIE_NAME,
    LOGIN_PAGE,
    AccessCookie,
    LoginPage,
    RequireLogin,
    serve_login,
)
from support_agent.page import PAGE, serve_page

PASSWORD = "senha-de-teste-longa"
NOW = 1_800_000_000.0
AGENTS_DIR = Path(__file__).resolve().parents[2] / "support_agent"
SESSIONS = "/apps/support_agent/users/visitor-abc123/sessions"


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock(NOW)


@pytest.fixture
def access(clock) -> AccessCookie:
    return AccessCookie(PASSWORD, clock=clock)


def with_cookie(value: str) -> dict[str, str]:
    return {"Cookie": f"{COOKIE_NAME}={value}"}


# --- o cookie ---------------------------------------------------------------


def test_issued_cookie_is_valid(access):
    assert access.is_valid(access.issue())


def test_cookie_expires(access, clock):
    value = access.issue()

    clock.now += ACCESS_TTL_S - 1
    assert access.is_valid(value)
    clock.now += 2
    assert not access.is_valid(value)


def test_cookie_with_a_longer_life_than_allowed_is_refused(clock):
    # Assinado com a mesma chave, mas com validade maior que a do servidor:
    # baixar a validade na configuração vale também para os cookies já emitidos.
    longer = AccessCookie(PASSWORD, ttl_s=ACCESS_TTL_S * 10, clock=clock).issue()

    assert not AccessCookie(PASSWORD, clock=clock).is_valid(longer)


def test_changing_the_password_ends_every_session(clock):
    old = AccessCookie("senha-antiga-longa", clock=clock).issue()

    assert not AccessCookie(PASSWORD, clock=clock).is_valid(old)


def forged_values(access: AccessCookie) -> list[str]:
    expires, signature = access.issue().split(".")
    return [
        "",
        "qualquer-coisa",
        f"{expires}.",
        f"{expires}.assinatura-falsa",
        # A mesma assinatura com a validade esticada.
        f"{int(expires) + 3600}.{signature}",
        f"{expires}.{signature}.extra",
        f"-{expires}.{signature}",
        f"{expires}.{signature[:-1]}",
        f"０{expires}.{signature}",
        f"{expires}.{signature}é",
    ]


def test_forged_cookies_are_refused(access):
    for value in forged_values(access):
        assert not access.is_valid(value), value


def test_empty_password_is_not_accepted_as_configuration():
    with pytest.raises(ValueError):
        AccessCookie("")


def test_password_check(access):
    assert access.password_matches(PASSWORD)
    # Quem cola a senha do e-mail costuma trazer um espaço ou uma quebra de linha.
    assert access.password_matches(f" {PASSWORD}\n")
    assert not access.password_matches(PASSWORD[:-1])
    assert not access.password_matches("")
    assert not access.password_matches(PASSWORD + "x")


# --- a trava, por HTTP --------------------------------------------------------


@pytest.fixture
def client(access) -> TestClient:
    app = FastAPI()

    @app.get("/")
    async def page() -> str:
        return "página"

    @app.post("/run")
    async def run() -> list[str]:
        return ["chamou o modelo"]

    @app.get("/docs")
    async def docs() -> str:
        return "documentação"

    @app.websocket("/run_live")
    async def live(ws: WebSocket) -> None:
        await ws.accept()
        await ws.send_text("open")
        await ws.close()

    login_page = LoginPage()
    serve_login(app, access, login_page)
    app.add_middleware(RequireLogin, access=access, page=login_page)
    # https: o cookie é Secure, e o cliente de teste só o devolve em https.
    return TestClient(app, base_url="https://testserver")


def log_in(client: TestClient, password: str = PASSWORD):
    return client.post("/login", data={"password": password}, follow_redirects=False)


def test_without_session_the_root_serves_the_login_page(client):
    response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert 'name="password"' in response.text
    assert "página" not in response.text
    # A caixa cinza do navegador só aparece com este cabeçalho.
    assert "www-authenticate" not in response.headers


@pytest.mark.parametrize(("method", "path"), [("POST", "/run"), ("GET", "/docs")])
def test_without_session_the_api_answers_401_without_a_browser_challenge(client, method, path):
    response = client.request(method, path)

    assert response.status_code == 401
    assert "www-authenticate" not in response.headers
    assert "chamou o modelo" not in response.text


def test_the_old_basic_header_no_longer_opens_anything(client):
    basic = "Basic " + base64.b64encode(f"avaliador:{PASSWORD}".encode()).decode()

    assert client.post("/run", headers={"Authorization": basic}).status_code == 401
    assert "página" not in client.get("/", headers={"Authorization": basic}).text


def test_wrong_password_returns_the_same_page_with_a_notice(client):
    response = log_in(client, "senha-errada")

    assert response.status_code == 401
    assert 'name="password"' in response.text
    assert "Senha incorreta." in response.text
    assert "set-cookie" not in response.headers


def test_the_first_visit_shows_no_notice(client):
    assert "Senha incorreta." not in client.get("/").text
    assert "expirou" not in client.get("/").text


def test_right_password_sets_a_signed_cookie_and_goes_to_the_chat(client):
    response = log_in(client)

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{COOKIE_NAME}=")
    attributes = {a.strip().lower() for a in cookie.split(";")[1:]}
    assert {"httponly", "secure", "samesite=strict", "path=/"} <= attributes
    assert f"max-age={ACCESS_TTL_S}" in attributes
    assert not any(a.startswith("domain") for a in attributes)
    # O valor é só validade e assinatura: nem a senha nem algo derivado dela à vista.
    assert PASSWORD not in cookie


def test_after_login_everything_opens(client):
    log_in(client)

    assert client.get("/").json() == "página"
    assert client.post("/run").json() == ["chamou o modelo"]


def test_forged_cookie_does_not_open(client, access):
    # Só os ASCII: o cliente HTTP não manda cabeçalho com outro caractere.
    for value in filter(str.isascii, forged_values(access)):
        assert client.post("/run", headers=with_cookie(value)).status_code == 401, value
        assert "página" not in client.get("/", headers=with_cookie(value)).text


def test_expired_cookie_returns_to_the_login_page(client, access, clock):
    value = access.issue()
    clock.now += ACCESS_TTL_S + 1

    assert client.post("/run", headers=with_cookie(value)).status_code == 401
    assert 'name="password"' in client.get("/", headers=with_cookie(value)).text


def test_the_chat_sends_an_expired_visitor_to_the_login_with_a_notice(client):
    # O navegador apaga o cookie vencido; quem avisa é o endereço para onde a
    # página do chat manda o visitante ao receber 401.
    response = client.get("/login?expired=1")

    assert response.status_code == 200
    assert "Sua sessão expirou" in response.text
    assert "/login?expired=1" in PAGE.read_text(encoding="utf-8")


def test_the_login_address_with_a_session_goes_to_the_chat(client, access):
    response = client.get("/login", headers=with_cookie(access.issue()), follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_websocket_without_session_is_rejected(client):
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/run_live"):
        pass


def test_websocket_with_session_opens(client, access):
    with client.websocket_connect("/run_live", headers=with_cookie(access.issue())) as ws:
        assert ws.receive_text() == "open"


def test_the_password_never_reaches_the_log(client, logs_json):
    log_in(client, "chute-errado-123")
    log_in(client)

    records = logs_json()
    text = str(records)
    assert "chute-errado-123" not in text
    assert PASSWORD not in text
    assert [r["message"] for r in records if r["message"].startswith("login")] == [
        "login failed",
        "login succeeded",
    ]


def test_login_attempts_are_logged_with_where_they_came_from(client, logs_json):
    client.post(
        "/login",
        data={"password": "errada"},
        headers={"X-Visitor-IP": "189.100.200.150", "X-Visitor-Country": "BR"},
    )

    (entry,) = [r for r in logs_json() if r["message"] == "login failed"]
    assert entry["visitor_ip"] == "189.100.200.150"
    assert entry["visitor_country"] == "BR"


# --- a página de entrada ------------------------------------------------------


def directives(response) -> dict[str, str]:
    header = response.headers["content-security-policy"]
    return {d.split()[0]: d.split(" ", 1)[1] for d in header.split("; ")}


def sha256(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


def login_html() -> str:
    return LOGIN_PAGE.read_text(encoding="utf-8")


@pytest.mark.parametrize("request_login", [lambda c: c.get("/"), lambda c: log_in(c, "errada")])
def test_login_page_csp_allows_no_script_and_posts_only_to_itself(client, request_login):
    response = request_login(client)
    policy = directives(response)
    style = login_html().split("<style>", 1)[1].split("</style>", 1)[0]

    assert policy["default-src"] == "'none'"
    assert policy["script-src"] == "'none'"
    assert policy["style-src"] == sha256(style)
    assert policy["form-action"] == "'self'"
    assert policy["frame-ancestors"] == "'none'"
    assert policy["base-uri"] == "'none'"
    assert "unsafe" not in " ".join(policy.values())
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["x-content-type-options"] == "nosniff"
    # Não é no-referrer: com ele, o Chrome manda Origin: null no envio do
    # formulário, e o ADK recusa o POST.
    assert response.headers["referrer-policy"] == "same-origin"
    assert "no-store" in response.headers["cache-control"]


def test_login_page_has_no_script_and_loads_nothing_external():
    html = login_html()

    assert "<script" not in html
    assert re.search(r"\son[a-z]+\s*=", html) is None
    assert "style=" not in html
    assert "http://" not in html
    assert "https://" not in html


def test_login_form_is_a_plain_password_form():
    html = login_html()

    assert '<form method="post" action="/login"' in html
    assert 'type="password"' in html
    assert 'autocomplete="current-password"' in html
    assert ">Entrar<" in html
    assert "Lia · Atendimento LogiBR" in html


def test_login_page_uses_the_chat_palette():
    # As duas páginas têm o próprio <style> (a CSP é por hash do conteúdo); a
    # paleta tem de ser a mesma nas duas.
    def palette(html: str) -> list[str]:
        return re.findall(r":root \{[^}]*\}", html)

    assert palette(login_html()) == palette(PAGE.read_text(encoding="utf-8"))
    assert len(palette(login_html())) == 2


def test_login_page_tells_the_visitor_what_is_recorded():
    text = " ".join(login_html().split())

    assert "Registramos IP, país e navegador" in text
    assert "30 dias" in text


# --- o servidor montado como em main.py ---------------------------------------


def settings(**changes) -> ServerSettings:
    base = ServerSettings(
        web_ui=False,
        access_password=PASSWORD,
        requests_per_minute=20,
        requests_per_day=300,
        requests_per_visitor_per_minute=10,
        requests_per_visitor_per_day=60,
        proxy_secret=None,
        max_model_calls_per_message=8,
    )
    return replace(base, **changes)


def exposed(server: ServerSettings) -> TestClient:
    app = get_fast_api_app(
        agents_dir=str(AGENTS_DIR),
        session_service_uri="memory://",
        use_local_storage=False,
        web=False,
    )
    serve_page(app)
    install_access_controls(app, server)
    return TestClient(app, base_url="https://testserver")


def test_the_conversation_works_after_login():
    client = exposed(settings())

    assert 'name="password"' in client.get("/").text
    assert client.post(SESSIONS, json={}).status_code == 401
    log_in(client)
    assert "Lia · Atendimento LogiBR" in client.get("/").text
    assert "<script>" in client.get("/").text
    assert client.post(SESSIONS, json={}).json()["id"]


def test_login_attempts_spend_the_usage_budget():
    # Quem tenta adivinhar a senha esbarra no mesmo orçamento de quem conversa.
    client = exposed(settings(requests_per_minute=3))

    assert [log_in(client, "errada").status_code for _ in range(3)] == [401] * 3
    response = log_in(client)
    assert response.status_code == 429
    assert "set-cookie" not in response.headers


def test_login_attempts_are_limited_per_visitor():
    proxy = {"X-Proxy-Secret": "segredo-do-worker-longo"}
    client = exposed(
        settings(proxy_secret="segredo-do-worker-longo", requests_per_visitor_per_minute=2)
    )

    def attempt(ip: str) -> int:
        headers = proxy | {"X-Visitor-IP": ip}
        return client.post(
            "/login", data={"password": "errada"}, headers=headers, follow_redirects=False
        ).status_code

    assert [attempt("189.100.200.150") for _ in range(3)] == [401, 401, 429]
    assert attempt("200.221.11.100") == 401


def test_without_the_proxy_secret_not_even_the_login_page_shows():
    client = exposed(settings(proxy_secret="segredo-do-worker-longo"))

    response = client.get("/")
    assert response.status_code == 403
    assert 'name="password"' not in response.text


@pytest.mark.parametrize(
    "body",
    [
        {"content": b'{"password": "x"}', "headers": {"content-type": "application/json"}},
        {"data": {"password": PASSWORD, "outro": "campo"}},
        {"content": f"password={PASSWORD}&password={PASSWORD}".encode()},
        {"data": {"password": "x" * 257}},
        {"data": {"senha": PASSWORD}},
        {"content": b"password=%FF%FE"},
    ],
)
def test_login_accepts_only_the_form_the_page_sends(body):
    client = exposed(settings(requests_per_minute=1))

    response = client.post("/login", follow_redirects=False, **body)
    assert response.status_code == 400
    # Corpo recusado não gasta o orçamento: o login seguinte ainda passa.
    assert log_in(client).status_code == 303


@pytest.mark.parametrize("method", ["PUT", "DELETE", "PATCH"])
def test_only_get_and_post_open_the_login_address(method):
    assert exposed(settings()).request(method, "/login").status_code == 404


def test_without_a_password_there_is_no_login():
    # Na própria máquina, sem ACCESS_PASSWORD: a página abre direto.
    client = exposed(settings(access_password=None))

    assert "Lia · Atendimento LogiBR" in client.get("/").text
    assert client.post(SESSIONS, json={}).status_code == 200


def test_the_adk_refuses_a_login_form_sent_with_a_null_origin():
    # O navegador manda "Origin: null" no envio de formulário quando a página
    # tem Referrer-Policy: no-referrer. A conferência de origem do ADK recusa,
    # e por isso a página de entrada usa same-origin.
    client = exposed(settings())
    form = {"password": PASSWORD}

    refused = client.post("/login", data=form, headers={"Origin": "null"}, follow_redirects=False)
    accepted = client.post(
        "/login", data=form, headers={"Origin": "https://testserver"}, follow_redirects=False
    )

    assert refused.status_code == 403
    assert accepted.status_code == 303
