from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.testclient import TestClient

from support_agent.page import serve_page


def adk_like_app() -> FastAPI:
    app = FastAPI()

    @app.get("/")
    async def adk_root() -> RedirectResponse:
        return RedirectResponse("/dev-ui/")

    @app.get("/list-apps")
    async def list_apps() -> list[str]:
        return ["support_agent"]

    return app


def test_root_serves_the_portuguese_page_instead_of_the_adk_redirect():
    app = adk_like_app()
    serve_page(app)

    response = TestClient(app).get("/", follow_redirects=False)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert '<html lang="pt-BR">' in response.text
    assert "Lia · Atendimento LogiBR" in response.text


def test_other_routes_keep_responding():
    app = adk_like_app()
    serve_page(app)

    assert TestClient(app).get("/list-apps").json() == ["support_agent"]


def test_page_loads_nothing_external():
    # Sem fonte, script ou estilo de terceiros: funciona atrás de um túnel e não
    # entrega a conversa a ninguém além do próprio servidor.
    from support_agent.page import PAGE

    html = PAGE.read_text(encoding="utf-8")

    assert "http://" not in html
    assert "https://" not in html
    assert "<script src" not in html


def test_opening_the_page_logs_where_the_visitor_came_from(logs_json):
    app = adk_like_app()
    serve_page(app)

    TestClient(app).get(
        "/",
        headers={
            "X-Visitor-IP": "189.100.200.150",
            "X-Visitor-Country": "BR",
            "User-Agent": "Mozilla/5.0 (teste)",
        },
    )

    (entry,) = [r for r in logs_json() if r["message"] == "page opened"]
    assert entry["visitor_ip"] == "189.100.200.150"
    assert entry["visitor_country"] == "BR"
    assert entry["user_agent"] == "Mozilla/5.0 (teste)"


def test_without_proxy_the_log_uses_the_forwarded_address(logs_json):
    app = adk_like_app()
    serve_page(app)

    TestClient(app).get("/", headers={"X-Forwarded-For": "200.221.11.100, 10.0.0.1"})

    (entry,) = [r for r in logs_json() if r["message"] == "page opened"]
    assert entry["visitor_ip"] == "200.221.11.100"
    assert entry["visitor_country"] is None


def test_page_asks_intermediaries_not_to_transform_it():
    app = adk_like_app()
    serve_page(app)

    assert "no-transform" in TestClient(app).get("/").headers["cache-control"]


def inline(tag: str) -> str:
    from support_agent.page import PAGE

    html = PAGE.read_text(encoding="utf-8")
    return html.split(f"<{tag}>", 1)[1].split(f"</{tag}>", 1)[0]


def sha256(text: str) -> str:
    import base64
    import hashlib

    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


def csp() -> dict[str, str]:
    app = adk_like_app()
    serve_page(app)
    header = TestClient(app).get("/").headers["content-security-policy"]
    return {d.split()[0]: d.split(" ", 1)[1] for d in header.split("; ")}


def test_page_only_runs_its_own_script_and_style():
    # Hash do conteúdo, e não 'unsafe-inline': um script que alguém consiga
    # injetar na página tem outro hash e não roda.
    policy = csp()

    assert policy["default-src"] == "'none'"
    assert policy["script-src"] == sha256(inline("script"))
    assert policy["style-src"] == sha256(inline("style"))
    assert "unsafe" not in " ".join(policy.values())


def test_page_talks_only_to_its_own_server_and_cannot_be_framed():
    policy = csp()

    assert policy["connect-src"] == "'self'"
    assert policy["frame-ancestors"] == "'none'"
    assert policy["form-action"] == "'none'"
    assert policy["base-uri"] == "'none'"


def test_page_sends_the_other_security_headers():
    app = adk_like_app()
    serve_page(app)
    headers = TestClient(app).get("/").headers

    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["strict-transport-security"].startswith("max-age=")


def test_page_tells_the_visitor_what_is_recorded():
    # O registro de acesso (page opened) grava IP, país e navegador: a página
    # precisa dizer isso a quem a abre.
    from support_agent.page import PAGE

    text = " ".join(PAGE.read_text(encoding="utf-8").split())

    assert "Registramos IP, país e navegador de acesso, por 30 dias" in text
