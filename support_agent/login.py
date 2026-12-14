"""Página de entrada e sessão de acesso por cookie assinado (decisão 51).

Quem digita a senha certa recebe um cookie com a validade e a assinatura HMAC
dessa validade. O servidor não guarda nada: confere a assinatura e a hora a cada
requisição. "Sessão de acesso" aqui é esse cookie, e não a sessão de conversa
do ADK.

Continua sendo uma trava de demonstração, não autenticação: a senha é uma só,
igual para todos, e não identifica ninguém (decisão 31).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import FastAPI
from starlette.datastructures import Headers
from starlette.requests import Request, cookie_parser
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from support_agent.page import security_headers, visitor_fields

LOGIN_PAGE = Path(__file__).resolve().parent.parent / "web" / "login.html"
LOGIN_PATH = "/login"
# __Host-: o navegador só aceita este cookie com Secure, Path=/ e sem Domain,
# vindo de HTTPS. Nenhum subdomínio consegue escrevê-lo nem lê-lo.
COOKIE_NAME = "__Host-lia_access"
# Algumas horas: dá para mostrar a demonstração com calma, e um cookie copiado
# não vale por muito tempo.
ACCESS_TTL_S = 4 * 3600
# Bem acima de qualquer senha gerada (token_urlsafe(15) tem 20 caracteres).
MAX_PASSWORD_CHARS = 256
# Separa esta chave de qualquer outro uso da mesma senha. Trocar o rótulo
# invalida todos os cookies emitidos.
_KEY_LABEL = b"lia-access-cookie-v1"
_EXPIRES = re.compile(r"[0-9]{1,12}")

# Os únicos textos que entram na página; nada do que o visitante manda volta nela.
_NOTICES = {
    "wrong_password": "Senha incorreta.",
    "expired": "Sua sessão expirou. Digite a senha de novo.",
}
_NOTICE_SLOT = "<!-- notice -->"
# O mesmo ícone de alerta da página do chat.
_ALERT_ICON = (
    '<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">'
    '<path d="M12 4 2.8 19.5h18.4L12 4Z"/><path d="M12 10v4.200M12 17v.1"/></svg>'
)

logger = logging.getLogger(__name__)


class AccessCookie:
    """Confere a senha e emite e confere o cookie de acesso.

    A chave do HMAC é derivada da própria senha: não há segredo novo para
    guardar, e trocar a senha encerra todas as sessões de acesso de uma vez.
    """

    def __init__(
        self,
        password: str,
        ttl_s: int = ACCESS_TTL_S,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not password:
            raise ValueError("empty password")
        self._password = password.encode()
        self._key = hmac.new(self._password, _KEY_LABEL, hashlib.sha256).digest()
        self.ttl_s = ttl_s
        self._clock = clock

    def password_matches(self, attempt: str) -> bool:
        # Tempo constante: a demora da resposta não revela quantos caracteres batem.
        return secrets.compare_digest(attempt.strip().encode(), self._password)

    def issue(self) -> str:
        expires = str(int(self._clock()) + self.ttl_s)
        return f"{expires}.{self._sign(expires)}"

    def is_valid(self, value: str) -> bool:
        expires, separator, signature = value.partition(".")
        if not separator or not _EXPIRES.fullmatch(expires) or not signature.isascii():
            return False
        if not secrets.compare_digest(signature, self._sign(expires)):
            return False
        # A validade também tem teto: baixar ACCESS_TTL_S vale para cookies já emitidos.
        now = self._clock()
        return now < int(expires) <= now + self.ttl_s

    def in_request(self, scope: Scope) -> bool:
        cookies = cookie_parser(Headers(scope=scope).get("cookie", ""))
        return self.is_valid(cookies.get(COOKIE_NAME, ""))

    def _sign(self, expires: str) -> str:
        digest = hmac.new(self._key, f"v1.{expires}".encode(), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def parse_login_form(body: bytes) -> str | None:
    """A senha do formulário da página, ou None se o corpo não for esse formulário.

    O navegador manda password=... em application/x-www-form-urlencoded. Campo a
    mais, campo repetido ou senha acima de MAX_PASSWORD_CHARS: None.
    """
    try:
        fields = parse_qs(
            body.decode("ascii"),
            keep_blank_values=True,
            strict_parsing=True,
            max_num_fields=2,
            errors="strict",
        )
    except (UnicodeDecodeError, ValueError):
        return None
    values = fields.get("password")
    if fields.keys() != {"password"} or values is None or len(values) != 1:
        return None
    if len(values[0]) > MAX_PASSWORD_CHARS:
        return None
    return values[0]


class LoginPage:
    """web/login.html, com os cabeçalhos de segurança e um aviso opcional."""

    def __init__(self, file: Path = LOGIN_PAGE) -> None:
        self._html = file.read_text(encoding="utf-8")
        # Sem script: a CSP fica script-src 'none'. O formulário só pode ser
        # enviado ao próprio servidor (form-action 'self').
        self._headers = security_headers(self._html, form_action="'self'") | {
            "Cache-Control": "no-store, no-transform",
            # Com no-referrer, o Chrome manda "Origin: null" no envio do
            # formulário, e o app do ADK recusa (403, "origin not allowed").
            # same-origin manda a origem só ao próprio servidor; a página não
            # tem link para fora.
            "Referrer-Policy": "same-origin",
        }

    def response(self, notice: str | None = None, status_code: int = 200) -> Response:
        html = self._html.replace(_NOTICE_SLOT, _notice_html(notice), 1)
        return HTMLResponse(html, status_code=status_code, headers=self._headers)


def _notice_html(notice: str | None) -> str:
    if notice is None:
        return ""
    return f'<p class="notice" role="alert">{_ALERT_ICON}<span>{_NOTICES[notice]}</span></p>'


class RequireLogin:
    """Middleware ASGI: sem sessão de acesso válida, nada passa além da entrada.

    GET / devolve a página de entrada; /login segue para as rotas abaixo (a
    lista de rotas e o orçamento de uso continuam valendo para ele); o resto
    recebe 401 sem WWW-Authenticate, que é o cabeçalho que faz o navegador
    abrir a caixa de usuário e senha. Fica na frente da lista de rotas: quem
    não entrou não descobre quais rotas existem.
    """

    def __init__(self, app: ASGIApp, access: AccessCookie, page: LoginPage) -> None:
        self._app = app
        self._access = access
        self._page = page

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or self._access.in_request(scope):
            await self._app(scope, receive, send)
        elif scope["type"] == "websocket":
            # Fechar antes de aceitar: o servidor responde 403 ao pedido de WebSocket.
            await send({"type": "websocket.close", "code": 1008})
        elif scope["path"] == LOGIN_PATH:
            await self._app(scope, receive, send)
        elif scope["path"] == "/" and scope["method"] in ("GET", "HEAD"):
            await self._page.response()(scope, receive, send)
        else:
            response = Response(
                "Entre pela página da demonstração.",
                status_code=401,
                media_type="text/plain; charset=utf-8",
            )
            await response(scope, receive, send)


def serve_login(app: FastAPI, access: AccessCookie, page: LoginPage) -> None:
    """GET e POST /login. Sem JavaScript: o formulário é HTML puro."""

    async def show(request: Request) -> Response:
        if access.in_request(request.scope):
            return RedirectResponse("/", status_code=303)
        # A página do chat manda para cá ao receber 401 (web/index.html).
        notice = "expired" if "expired" in request.query_params else None
        return page.response(notice)

    async def enter(request: Request) -> Response:
        attempt = parse_login_form(await request.body())
        if attempt is None:
            return Response("Requisição inválida.", status_code=400)
        # O log diz de onde e quando, nunca o que foi digitado.
        if not access.password_matches(attempt):
            logger.info("login failed", extra=visitor_fields(request))
            return page.response("wrong_password", status_code=401)
        logger.info("login succeeded", extra=visitor_fields(request))
        # 303: o navegador troca o POST por um GET da página do chat.
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(
            COOKIE_NAME,
            access.issue(),
            max_age=access.ttl_s,
            path="/",
            secure=True,
            httponly=True,
            samesite="strict",
        )
        return response

    # No começo da lista, como a página (support_agent/page.py).
    app.router.routes.insert(0, Route(LOGIN_PATH, show, methods=["GET"]))
    app.router.routes.insert(0, Route(LOGIN_PATH, enter, methods=["POST"]))
