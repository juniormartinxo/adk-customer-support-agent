"""Sobe a API mock: uv run python -m api_mock"""

import os

import uvicorn

from atendimento.observabilidade import configurar_logs

from .main import criar_app

configurar_logs()
uvicorn.run(
    criar_app(),
    # 127.0.0.1 por padrão; no contêiner, HOST=0.0.0.0.
    host=os.environ.get("HOST", "127.0.0.1"),
    port=int(os.environ.get("PORT", "8001")),
    # Sem a configuração de log do uvicorn: tudo sai pelo formatador JSON.
    log_config=None,
    access_log=False,
)
