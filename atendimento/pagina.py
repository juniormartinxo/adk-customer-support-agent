"""Página de conversa em português, servida na raiz do servidor do agente.

A interface que vem com o ADK (/dev-ui/) é de desenvolvimento e só existe em
inglês. Esta página fala com a mesma API (/run) e mostra a confirmação do
reembolso como botões.
"""

import logging
from pathlib import Path

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import FileResponse
from starlette.routing import Route

PAGINA = Path(__file__).resolve().parent.parent / "web" / "index.html"

logger = logging.getLogger(__name__)


def _visitante(requisicao: Request) -> dict[str, str | None]:
    """De onde veio quem abriu a página.

    Com o domínio próprio, a conexão chega do proxy, e o endereço real vem nos
    cabeçalhos que ele acrescenta (infra/cloudflare/worker.js). É informação
    para saber se e de onde acessaram, não prova: quem chama o serviço direto
    pode escrever o que quiser nesses cabeçalhos.
    """
    cabecalhos = requisicao.headers
    encaminhado = cabecalhos.get("x-forwarded-for", "").split(",")[0].strip()
    conexao = requisicao.client.host if requisicao.client else None
    return {
        "visitante_ip": cabecalhos.get("x-visitante-ip") or encaminhado or conexao,
        "visitante_pais": cabecalhos.get("x-visitante-pais"),
        "navegador": cabecalhos.get("user-agent", "")[:120],
    }


def servir_pagina(app: FastAPI, arquivo: Path = PAGINA) -> None:
    async def pagina(requisicao: Request) -> FileResponse:
        # Uma linha por abertura da página: é o registro de que alguém acessou.
        logger.info("página aberta", extra=_visitante(requisicao))
        # no-transform: nenhum intermediário deve alterar a página, o que inclui
        # scripts de estatística que um proxy queira injetar.
        return FileResponse(
            arquivo,
            media_type="text/html",
            headers={"Cache-Control": "no-store, no-transform"},
        )

    # No começo da lista: o ADK já registra "/" redirecionando para /dev-ui/, e
    # o Starlette atende com a primeira rota que casa.
    app.router.routes.insert(0, Route("/", pagina, methods=["GET"]))
