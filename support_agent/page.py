"""Página de conversa em português, servida na raiz do servidor do agente.

A interface que vem com o ADK (/dev-ui/) é de desenvolvimento e só existe em
inglês. Esta página fala com a mesma API (/run) e mostra a confirmação do
reembolso como botões.
"""

import base64
import hashlib
import logging
from pathlib import Path

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import FileResponse
from starlette.routing import Route

PAGE = Path(__file__).resolve().parent.parent / "web" / "index.html"

logger = logging.getLogger(__name__)


def visitor_fields(request: Request) -> dict[str, str | None]:
    """De onde veio quem abriu a página.

    Com o domínio próprio, a conexão chega do proxy, e o endereço real vem nos
    cabeçalhos que ele acrescenta (infra/cloudflare/worker.js). Com
    PROXY_SECRET definida, só o Worker alcança o servidor, e o IP é o que o
    Cloudflare viu. Sem ela (na própria máquina), quem chama o servidor pode
    escrever o que quiser nesses cabeçalhos.
    """
    headers = request.headers
    forwarded = headers.get("x-forwarded-for", "").split(",")[0].strip()
    peer_host = request.client.host if request.client else None
    return {
        "visitor_ip": headers.get("x-visitor-ip") or forwarded or peer_host,
        "visitor_country": headers.get("x-visitor-country"),
        "user_agent": headers.get("user-agent", "")[:120],
    }


def _inline_hash(html: str, tag: str) -> str:
    """Hash do conteúdo do único <script> ou <style> da página, no formato da CSP.

    Página sem a tag: 'none', isto é, nada desse tipo roda.
    """
    if f"<{tag}>" not in html:
        return "'none'"
    content = html.split(f"<{tag}>", 1)[1].split(f"</{tag}>", 1)[0]
    digest = base64.b64encode(hashlib.sha256(content.encode()).digest()).decode()
    return f"'sha256-{digest}'"


def security_headers(html: str, form_action: str = "'none'") -> dict[str, str]:
    """Cabeçalhos de segurança da página.

    A CSP libera o script e o estilo da página pelo hash do conteúdo, e não por
    'unsafe-inline': um script injetado teria outro hash e não rodaria. A
    página só fala com o próprio servidor (connect-src) e não pode ser posta
    dentro de outro site (frame-ancestors), o que impede alguém de enquadrá-la
    para induzir um clique em Confirmar. O hash é calculado ao subir o
    servidor, então editar a página não exige atualizar nada aqui.

    form_action: para onde um <form> pode ser enviado. 'none' na página do
    chat, cujo formulário é tratado pelo script; 'self' na página de entrada.
    """
    policy = "; ".join(
        [
            "default-src 'none'",
            f"script-src {_inline_hash(html, 'script')}",
            f"style-src {_inline_hash(html, 'style')}",
            "connect-src 'self'",
            # O ícone vazio da aba (<link rel="icon" href="data:,">).
            "img-src data:",
            "base-uri 'none'",
            f"form-action {form_action}",
            "frame-ancestors 'none'",
        ]
    )
    return {
        "Content-Security-Policy": policy,
        "X-Content-Type-Options": "nosniff",
        # Para navegadores sem frame-ancestors.
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        # Só vale em HTTPS; em http://localhost o navegador ignora.
        "Strict-Transport-Security": "max-age=31536000",
    }


def serve_page(app: FastAPI, file: Path = PAGE) -> None:
    headers = security_headers(file.read_text(encoding="utf-8")) | {
        # no-transform: nenhum intermediário deve alterar a página, o que inclui
        # scripts de estatística que um proxy queira injetar.
        "Cache-Control": "no-store, no-transform",
    }

    async def page(request: Request) -> FileResponse:
        # Uma linha por abertura da página: é o registro de que alguém acessou.
        logger.info("page opened", extra=visitor_fields(request))
        return FileResponse(file, media_type="text/html", headers=headers)

    # No começo da lista: o ADK já registra "/" redirecionando para /dev-ui/, e
    # o Starlette atende com a primeira rota que casa.
    app.router.routes.insert(0, Route("/", page, methods=["GET"]))
