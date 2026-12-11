"""Senha de acesso para quando o servidor fica exposto na internet.

É uma trava de demonstração, não autenticação: uma senha só, igual para todos,
enviada por HTTP Basic. Ela impede que um desconhecido com o endereço converse
com o agente e gaste a cota do modelo. Não identifica ninguém e não limita o uso
de quem tem a senha. Só faz sentido atrás de HTTPS.
"""

import base64
import binascii
import secrets

from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

_DESAFIO = {"WWW-Authenticate": 'Basic realm="Atendimento LogiBR", charset="UTF-8"'}


class ExigirSenha:
    """Middleware ASGI: barra toda requisição HTTP e WebSocket sem a senha.

    Fica na frente de todas as rotas, e não só da página: a API do agente
    (/run) é o que de fato gasta a cota.
    """

    def __init__(self, app: ASGIApp, senha: str) -> None:
        if not senha:
            raise ValueError("senha vazia")
        self._app = app
        self._senha = senha.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or self._autorizado(scope):
            await self._app(scope, receive, send)
        elif scope["type"] == "http":
            resposta = Response(
                "Senha necessária.",
                status_code=401,
                headers=_DESAFIO,
                media_type="text/plain; charset=utf-8",
            )
            await resposta(scope, receive, send)
        else:
            # Fechar antes de aceitar: o servidor responde 403 ao pedido de WebSocket.
            await send({"type": "websocket.close", "code": 1008})

    def _autorizado(self, scope: Scope) -> bool:
        esquema, _, credencial = Headers(scope=scope).get("authorization", "").partition(" ")
        if esquema.lower() != "basic":
            return False
        try:
            # O nome de usuário é ignorado: só a senha vale.
            _, separador, senha = base64.b64decode(credencial, validate=True).partition(b":")
        except (binascii.Error, ValueError):
            return False
        # Tempo constante: a demora da resposta não revela quantos caracteres batem.
        return bool(separador) and secrets.compare_digest(senha, self._senha)
