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

RAIZ = Path(__file__).resolve().parent

# Precisa vir antes de importar o agente, que lê MODELO no import. Uma variável
# já definida no ambiente vence os arquivos; .env.local vence .env.
load_dotenv(RAIZ / ".env.local")
load_dotenv(RAIZ / ".env")

from fastapi import FastAPI  # noqa: E402
from google.adk.cli.fast_api import get_fast_api_app  # noqa: E402

from atendimento.acesso import ExigirSenha  # noqa: E402
from atendimento.observabilidade import configurar_logs, configurar_telemetria  # noqa: E402
from atendimento.pagina import servir_pagina  # noqa: E402


def criar_app() -> FastAPI:
    configurar_logs()
    # Antes do app: os provedores do OpenTelemetry só podem ser definidos uma vez.
    configurar_telemetria()
    app = get_fast_api_app(
        # A pasta do agente, e não a raiz: assim a interface lista só "atendimento".
        agents_dir=str(RAIZ / "atendimento"),
        # Sessão em memória, de propósito: a confirmação de tool do ADK não
        # funciona com DatabaseSessionService nem VertexAiSessionService. O custo
        # é perder as conversas quando o processo reinicia.
        session_service_uri="memory://",
        use_local_storage=False,
        # A interface de desenvolvimento do ADK, em inglês, fica em /dev-ui/.
        web=os.environ.get("INTERFACE_WEB", "true").strip().lower() == "true",
    )
    # A página de conversa em português, na raiz.
    servir_pagina(app)
    senha = os.environ.get("ACESSO_SENHA", "").strip()
    if senha:
        # Na frente de tudo, API inclusive. Ver atendimento/acesso.py.
        app.add_middleware(ExigirSenha, senha=senha)
    # De novo depois do app, para valer sobre handlers que o ADK tenha criado.
    configurar_logs()
    if not senha:
        logging.getLogger(__name__).warning(
            "servidor sem senha de acesso (ACESSO_SENHA): não exponha na internet"
        )
    return app


if __name__ == "__main__":
    uvicorn.run(
        criar_app(),
        # 127.0.0.1 por padrão; no contêiner, HOST=0.0.0.0.
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8080")),
        log_config=None,
        access_log=False,
    )
