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

PAGE = Path(__file__).resolve().parent.parent / "web" / "index.html"

logger = logging.getLogger(__name__)


def _visitor(request: Request) -> dict[str, str | None]:
    """De onde veio quem abriu a página.

    Com o domínio próprio, a conexão chega do proxy, e o endereço real vem nos
    cabeçalhos que ele acrescenta (infra/cloudflare/worker.js). É informação
    para saber se e de onde acessaram, não prova: quem chama o serviço direto
    pode escrever o que quiser nesses cabeçalhos.
    """
    headers = request.headers
    forwarded = headers.get("x-forwarded-for", "").split(",")[0].strip()
    peer_host = request.client.host if request.client else None
    return {
        "visitor_ip": headers.get("x-visitor-ip") or forwarded or peer_host,
        "visitor_country": headers.get("x-visitor-country"),
        "user_agent": headers.get("user-agent", "")[:120],
    }


def serve_page(app: FastAPI, file: Path = PAGE) -> None:
    async def page(request: Request) -> FileResponse:
        # Uma linha por abertura da página: é o registro de que alguém acessou.
        logger.info("page opened", extra=_visitor(request))
        # no-transform: nenhum intermediário deve alterar a página, o que inclui
        # scripts de estatística que um proxy queira injetar.
        return FileResponse(
            file,
            media_type="text/html",
            headers={"Cache-Control": "no-store, no-transform"},
        )

    # No começo da lista: o ADK já registra "/" redirecionando para /dev-ui/, e
    # o Starlette atende com a primeira rota que casa.
    app.router.routes.insert(0, Route("/", page, methods=["GET"]))
