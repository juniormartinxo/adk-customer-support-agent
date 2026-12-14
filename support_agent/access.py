"""Quem alcança o quê quando o servidor fica exposto na internet.

Três travas, todas middleware ASGI na frente de todas as rotas, montadas por
install_access_controls nesta ordem, de fora para dentro:
- RequireProxy: só passa quem veio pelo Worker do Cloudflare;
- RequireLogin (support_agent/login.py): a senha, digitada na página de
  entrada, vira um cookie de sessão de acesso assinado;
- PageRoutesOnly: só as rotas que as páginas usam ficam abertas.
Por dentro delas, o orçamento de uso (support_agent/limits.py).
"""

import json
import re
import secrets
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI
from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from support_agent.config import ServerSettings
from support_agent.limits import UsageBudget
from support_agent.login import (
    LOGIN_PATH,
    AccessCookie,
    LoginPage,
    RequireLogin,
    parse_login_form,
    serve_login,
)


class RequireProxy:
    """Middleware ASGI: só atende quem chegou pelo Worker do Cloudflare.

    O endereço run.app do Cloud Run é público. Quem o chamava direto pulava o
    Worker e escrevia o próprio X-Visitor-IP, o IP que vai para o log e que o
    limite por visitante usa. O Worker manda um segredo em X-Proxy-Secret
    (infra/cloudflare/worker.js); sem ele, 403. Fica na frente da senha:
    sem o segredo, nem a página de entrada aparece.
    """

    def __init__(self, app: ASGIApp, secret: str) -> None:
        if not secret:
            raise ValueError("empty proxy secret")
        self._app = app
        self._secret = secret.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self._app(scope, receive, send)
            return
        received = Headers(scope=scope).get("x-proxy-secret", "").encode()
        if secrets.compare_digest(received, self._secret):
            await self._app(scope, receive, send)
        elif scope["type"] == "http":
            await _plain(403, "Acesse a demonstração pelo endereço dela.")(scope, receive, send)
        else:
            await send({"type": "websocket.close", "code": 1008})


# O tamanho do campo de mensagem em web/index.html (maxlength).
MAX_MESSAGE_CHARS = 1000
# Folga para o JSON em volta de uma mensagem de 1000 caracteres de até 4 bytes.
MAX_BODY_BYTES = 16 * 1024

_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_RUN_FIELDS = {"app_name", "user_id", "session_id", "new_message"}
_CONFIRMATION = "adk_request_confirmation"

BodyCheck = Callable[[bytes], bool]


def _json(check: Callable[[Any], bool]) -> BodyCheck:
    """Conferência de um corpo JSON: o que não é JSON é recusado."""

    def parsed(body: bytes) -> bool:
        try:
            return check(json.loads(body))
        except (ValueError, RecursionError):
            return False

    return parsed


def _is_login_form(body: bytes) -> bool:
    """Entrada: só o campo da senha, como o formulário de web/login.html manda."""
    return parse_login_form(body) is not None


def _is_empty_object(body: Any) -> bool:
    """Criação de sessão: a página manda {}.

    O ADK aceitaria session_id, state e events: id escolhido pelo cliente e um
    histórico inventado, com respostas de tool que nunca rodaram.
    """
    return body == {}


def _is_page_message(body: Any) -> bool:
    """/run: os quatro campos que a página manda, e uma parte só, do usuário.

    De fora ficam state_delta (escrever no estado da sessão), invocation_id e
    function_call_event_id (retomar uma execução), custom_metadata e
    service_tier, que o ADK aceitaria.
    """
    if not isinstance(body, dict) or body.keys() != _RUN_FIELDS:
        return False
    if body["app_name"] != "support_agent":
        return False
    if not all(
        isinstance(body[k], str) and _ID.fullmatch(body[k]) for k in ("user_id", "session_id")
    ):
        return False
    message = body["new_message"]
    if not isinstance(message, dict) or message.keys() != {"role", "parts"}:
        return False
    if message["role"] != "user" or not isinstance(message["parts"], list):
        return False
    if len(message["parts"]) != 1:
        return False
    part = message["parts"][0]
    return _is_text(part) or _is_confirmation_answer(part)


def _is_text(part: Any) -> bool:
    if not isinstance(part, dict) or part.keys() != {"text"} or not isinstance(part["text"], str):
        return False
    return bool(part["text"].strip()) and len(part["text"]) <= MAX_MESSAGE_CHARS


def _is_confirmation_answer(part: Any) -> bool:
    """O clique em Confirmar ou Cancelar. Que a resposta corresponda a uma
    confirmação pedida de verdade, quem confere é o ADK."""
    if not isinstance(part, dict) or part.keys() != {"function_response"}:
        return False
    answer = part["function_response"]
    return (
        isinstance(answer, dict)
        and answer.keys() == {"id", "name", "response"}
        and answer["name"] == _CONFIRMATION
        and isinstance(answer["id"], str)
        and _ID.fullmatch(answer["id"]) is not None
        and isinstance(answer["response"], dict)
        and answer["response"].keys() == {"confirmed"}
        and isinstance(answer["response"]["confirmed"], bool)
    )


# O que web/index.html e web/login.html chamam, e nada mais, com o corpo que
# mandam. Expressão inteira (fullmatch): uma barra a mais, um app de outro nome
# ou um id com barra não casam. GET e HEAD não têm corpo a conferir.
_PAGE_ROUTES: tuple[tuple[str, re.Pattern[str], BodyCheck | None], ...] = (
    ("GET", re.compile(r"/"), None),
    ("HEAD", re.compile(r"/"), None),
    (
        "POST",
        re.compile(r"/apps/support_agent/users/[A-Za-z0-9_-]{1,64}/sessions"),
        _json(_is_empty_object),
    ),
    ("POST", re.compile(r"/run"), _json(_is_page_message)),
    ("GET", re.compile(re.escape(LOGIN_PATH)), None),
    ("POST", re.compile(re.escape(LOGIN_PATH)), _is_login_form),
)


class PageRoutesOnly:
    """Middleware ASGI: lista de rotas permitidas, 404 para o resto.

    O app do ADK traz dezenas de rotas (ler, alterar e apagar a sessão de
    qualquer usuário, rewind, artefatos, memória, /run_sse, /docs...). A página
    usa três, e a entrada mais duas (GET e POST /login). Em vez de tirar as que
    sobram, a lista diz as que ficam: uma rota que uma versão nova do ADK
    acrescente já nasce fechada.

    Nas rotas que ficam, o corpo também é conferido: só passa o formato que a
    página manda (400 para o resto, 413 acima de MAX_BODY_BYTES).
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            # A página não usa WebSocket.
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            # lifespan: início e fim do servidor, não é requisição.
            await self._app(scope, receive, send)
            return

        route = self._route(scope["method"], scope["path"])
        if route is None:
            await _plain(404, "Não encontrado.")(scope, receive, send)
            return
        check = route[2]
        if check is None:
            await self._app(scope, receive, send)
            return

        body = await _read_body(receive)
        if body is None:
            await _plain(413, "Mensagem grande demais.")(scope, receive, send)
            return
        if not check(body):
            await _plain(400, "Requisição inválida.")(scope, receive, send)
            return
        await self._app(scope, _replay(body, receive), send)

    @staticmethod
    def _route(method: str, path: str) -> tuple[str, re.Pattern[str], BodyCheck | None] | None:
        for route in _PAGE_ROUTES:
            if method == route[0] and route[1].fullmatch(path):
                return route
        return None


def _plain(status: int, text: str) -> Response:
    return Response(text, status_code=status, media_type="text/plain; charset=utf-8")


async def _read_body(receive: Receive) -> bytes | None:
    """Lê o corpo inteiro, ou None se passar do limite. Para de ler ao passar:
    um corpo enorme não chega a ficar todo na memória."""
    body = b""
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return None
        body += message.get("body", b"")
        if len(body) > MAX_BODY_BYTES:
            return None
        if not message.get("more_body", False):
            return body


def _replay(body: bytes, receive: Receive) -> Receive:
    """Entrega à rota o corpo que a trava já leu, e depois volta ao original."""
    delivered = False

    async def replay() -> Message:
        nonlocal delivered
        if delivered:
            return await receive()
        delivered = True
        return {"type": "http.request", "body": body, "more_body": False}

    return replay


def install_access_controls(app: FastAPI, settings: ServerSettings) -> None:
    """Monta as travas na ordem certa. Ver main.py.

    O Starlette executa primeiro o último middleware acrescentado. A ordem, de
    fora para dentro, é RequireProxy, RequireLogin, PageRoutesOnly e
    UsageBudget: o POST /login atravessa a lista de rotas (corpo conferido) e o
    orçamento (cada tentativa conta, o que segura quem tenta adivinhar a senha)
    antes de chegar à rota que confere a senha.
    """
    if settings.access_password:
        access = AccessCookie(settings.access_password)
        page = LoginPage()
        serve_login(app, access, page)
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
        # Sem a interface do ADK, só as rotas das páginas.
        app.add_middleware(PageRoutesOnly)
    if settings.access_password:
        # Na frente da lista de rotas: sem sessão de acesso, 401 em qualquer
        # caminho, sem revelar quais existem; GET / mostra a página de entrada.
        app.add_middleware(RequireLogin, access=access, page=page)
    if settings.proxy_secret:
        # A mais externa: sem o segredo do Worker, nem a página de entrada aparece.
        app.add_middleware(RequireProxy, secret=settings.proxy_secret)
