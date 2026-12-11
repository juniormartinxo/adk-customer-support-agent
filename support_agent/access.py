"""Quem alcança o quê quando o servidor fica exposto na internet.

Duas travas, ambas middleware ASGI na frente de todas as rotas:
- RequirePassword: a senha de acesso;
- PageRoutesOnly: só as rotas que a página usa ficam abertas.

Sobre a senha:
É uma trava de demonstração, não autenticação: uma senha só, igual para todos,
enviada por HTTP Basic. Ela impede que um desconhecido com o endereço converse
com o agente e gaste a cota do modelo. Não identifica ninguém e não limita o uso
de quem tem a senha. Só faz sentido atrás de HTTPS.
"""

import base64
import binascii
import re
import secrets

from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

_CHALLENGE = {"WWW-Authenticate": 'Basic realm="Atendimento LogiBR", charset="UTF-8"'}


class RequirePassword:
    """Middleware ASGI: barra toda requisição HTTP e WebSocket sem a senha.

    Fica na frente de todas as rotas, e não só da página: a API do agente
    (/run) é o que de fato gasta a cota.
    """

    def __init__(self, app: ASGIApp, password: str) -> None:
        if not password:
            raise ValueError("empty password")
        self._app = app
        self._password = password.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or self._authorized(scope):
            await self._app(scope, receive, send)
        elif scope["type"] == "http":
            response = Response(
                "Senha necessária.",
                status_code=401,
                headers=_CHALLENGE,
                media_type="text/plain; charset=utf-8",
            )
            await response(scope, receive, send)
        else:
            # Fechar antes de aceitar: o servidor responde 403 ao pedido de WebSocket.
            await send({"type": "websocket.close", "code": 1008})

    def _authorized(self, scope: Scope) -> bool:
        scheme, _, credential = Headers(scope=scope).get("authorization", "").partition(" ")
        if scheme.lower() != "basic":
            return False
        try:
            # O nome de usuário é ignorado: só a senha vale.
            _, separator, password = base64.b64decode(credential, validate=True).partition(b":")
        except (binascii.Error, ValueError):
            return False
        # Tempo constante: a demora da resposta não revela quantos caracteres batem.
        return bool(separator) and secrets.compare_digest(password, self._password)


# O que web/index.html chama, e nada mais. Expressão inteira (fullmatch): uma
# barra a mais, um app de outro nome ou um id com barra não casam.
_PAGE_ROUTES = (
    ("GET", re.compile(r"/")),
    ("HEAD", re.compile(r"/")),
    ("POST", re.compile(r"/apps/support_agent/users/[A-Za-z0-9_-]{1,64}/sessions")),
    ("POST", re.compile(r"/run")),
)


class PageRoutesOnly:
    """Middleware ASGI: lista de rotas permitidas, 404 para o resto.

    O app do ADK traz dezenas de rotas (ler, alterar e apagar a sessão de
    qualquer usuário, rewind, artefatos, memória, /run_sse, /docs...). A página
    usa três. Em vez de tirar as que sobram, a lista diz as que ficam: uma rota
    que uma versão nova do ADK acrescente já nasce fechada.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and self._allowed(scope["method"], scope["path"]):
            await self._app(scope, receive, send)
        elif scope["type"] == "http":
            await Response("Não encontrado.", status_code=404)(scope, receive, send)
        elif scope["type"] == "websocket":
            # A página não usa WebSocket.
            await send({"type": "websocket.close", "code": 1008})
        else:
            # lifespan: início e fim do servidor, não é requisição.
            await self._app(scope, receive, send)

    @staticmethod
    def _allowed(method: str, path: str) -> bool:
        return any(method == m and pattern.fullmatch(path) for m, pattern in _PAGE_ROUTES)
