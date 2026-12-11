"""Página de conversa em português, servida na raiz do servidor do agente.

A interface que vem com o ADK (/dev-ui/) é de desenvolvimento e só existe em
inglês. Esta página fala com a mesma API (/run) e mostra a confirmação do
reembolso como botões.
"""

from pathlib import Path

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import FileResponse
from starlette.routing import Route

PAGINA = Path(__file__).resolve().parent.parent / "web" / "index.html"


def servir_pagina(app: FastAPI, arquivo: Path = PAGINA) -> None:
    async def pagina(_: Request) -> FileResponse:
        return FileResponse(arquivo, media_type="text/html", headers={"Cache-Control": "no-store"})

    # No começo da lista: o ADK já registra "/" redirecionando para /dev-ui/, e
    # o Starlette atende com a primeira rota que casa.
    app.router.routes.insert(0, Route("/", pagina, methods=["GET"]))
