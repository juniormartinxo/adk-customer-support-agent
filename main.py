"""Servidor do agente: API do ADK e página de conversa, com logs JSON e OpenTelemetry.

Local:      uv run python main.py        (http://127.0.0.1:8080)
Contêiner:  docker compose up --build

O comando `adk web` também serve o agente, mas com o log padrão do ADK e sem a
configuração de telemetria deste arquivo.
"""

import logging
import os
from pathlib import Path

import uvicorn
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent

# Precisa vir antes de importar o agente, que lê MODEL no import. Uma variável
# já definida no ambiente vence os arquivos; .env.local vence .env.
load_dotenv(ROOT / ".env.local")
load_dotenv(ROOT / ".env")

from fastapi import FastAPI  # noqa: E402
from google.adk.cli.fast_api import get_fast_api_app  # noqa: E402

from support_agent.access import PageRoutesOnly, RequirePassword, RequireProxy  # noqa: E402
from support_agent.config import load_server_settings  # noqa: E402
from support_agent.limits import UsageBudget  # noqa: E402
from support_agent.observability import configure_logging, configure_telemetry  # noqa: E402
from support_agent.page import serve_page  # noqa: E402


def create_app() -> FastAPI:
    configure_logging()
    # Primeiro: uma combinação proibida para o servidor antes de ele subir.
    settings = load_server_settings()
    # Antes do app: os provedores do OpenTelemetry só podem ser definidos uma vez.
    configure_telemetry()
    app = get_fast_api_app(
        # A pasta do agente, e não a raiz: assim a interface lista só "support_agent".
        agents_dir=str(ROOT / "support_agent"),
        # Sessão em memória, de propósito: a confirmação de tool do ADK não
        # funciona com DatabaseSessionService nem VertexAiSessionService. O custo
        # é perder as conversas quando o processo reinicia.
        session_service_uri="memory://",
        use_local_storage=False,
        # A interface de desenvolvimento do ADK, em inglês, fica em /dev-ui/.
        web=settings.web_ui,
        # Sem isto, vale o padrão do ADK: 500 chamadas ao modelo por mensagem.
        max_llm_calls=settings.max_model_calls_per_message,
    )
    # A página de conversa em português, na raiz.
    serve_page(app)
    if not settings.web_ui:
        # Por dentro da lista: só requisição válida gasta o orçamento.
        app.add_middleware(
            UsageBudget,
            per_minute=settings.requests_per_minute,
            per_day=settings.requests_per_day,
            # Por IP só quando o IP vem do Worker, e não de quem chama.
            per_visitor=(
                (settings.requests_per_visitor_per_minute, settings.requests_per_visitor_per_day)
                if settings.proxy_secret
                else None
            ),
        )
        # Sem a interface do ADK, só as rotas da página. Ver support_agent/access.py.
        app.add_middleware(PageRoutesOnly)
    if settings.access_password:
        # Na frente de tudo, API e lista de rotas inclusive: sem a senha, 401
        # em qualquer caminho, sem revelar quais existem.
        app.add_middleware(RequirePassword, password=settings.access_password)
    if settings.proxy_secret:
        # A mais externa: sem o segredo do Worker, nem a senha é conferida.
        app.add_middleware(RequireProxy, secret=settings.proxy_secret)
    # De novo depois do app, para valer sobre handlers que o ADK tenha criado.
    configure_logging()
    if not settings.access_password:
        logging.getLogger(__name__).warning(
            "server has no access password (ACCESS_PASSWORD): do not expose it to the internet"
        )
    return app


if __name__ == "__main__":
    uvicorn.run(
        create_app(),
        # 127.0.0.1 por padrão; no contêiner, HOST=0.0.0.0.
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8080")),
        log_config=None,
        access_log=False,
    )
