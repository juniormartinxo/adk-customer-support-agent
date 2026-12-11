from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.testclient import TestClient

from atendimento.pagina import servir_pagina


def app_como_o_do_adk() -> FastAPI:
    app = FastAPI()

    @app.get("/")
    async def raiz_do_adk() -> RedirectResponse:
        return RedirectResponse("/dev-ui/")

    @app.get("/list-apps")
    async def listar() -> list[str]:
        return ["atendimento"]

    return app


def test_a_raiz_serve_a_pagina_em_portugues_no_lugar_do_redirecionamento_do_adk():
    app = app_como_o_do_adk()
    servir_pagina(app)

    resposta = TestClient(app).get("/", follow_redirects=False)

    assert resposta.status_code == 200
    assert resposta.headers["content-type"].startswith("text/html")
    assert '<html lang="pt-BR">' in resposta.text
    assert "Atendimento LogiBR" in resposta.text


def test_as_outras_rotas_continuam_respondendo():
    app = app_como_o_do_adk()
    servir_pagina(app)

    assert TestClient(app).get("/list-apps").json() == ["atendimento"]


def test_a_pagina_nao_carrega_nada_de_fora():
    # Sem fonte, script ou estilo de terceiros: funciona atrás de um túnel e não
    # entrega a conversa a ninguém além do próprio servidor.
    from atendimento.pagina import PAGINA

    html = PAGINA.read_text(encoding="utf-8")

    assert "http://" not in html
    assert "https://" not in html
    assert "<script src" not in html
