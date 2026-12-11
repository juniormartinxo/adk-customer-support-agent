"""Orçamento de uso do servidor: quantas requisições à API por minuto e por dia.

O orçamento é do servidor inteiro, e não por visitante. A senha é uma só e o IP
que chega ao serviço pode ser escrito por quem chama o endereço run.app direto
(decisão 33), então não há em quem confiar para separar visitantes. O que o
teto protege é o saldo pré-pago do modelo: passou do limite, 429 até a janela
andar, para todos.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

MINUTE_S = 60
DAY_S = 24 * 3600


class _Window:
    """Janela deslizante: guarda o instante de cada requisição aceita."""

    def __init__(self, limit: int, seconds: int) -> None:
        self.limit = limit
        self.seconds = seconds
        self._accepted: deque[float] = deque()

    def is_full(self, now: float) -> bool:
        while self._accepted and self._accepted[0] <= now - self.seconds:
            self._accepted.popleft()
        return len(self._accepted) >= self.limit

    def record(self, now: float) -> None:
        self._accepted.append(now)


class UsageBudget:
    """Middleware ASGI: cada POST gasta uma unidade das duas janelas.

    Só POST conta: é o que cria sessão e chama o modelo. Abrir a página, não.
    Requisição recusada não conta, para que insistir depois do limite não
    empurre a janela para a frente.
    """

    def __init__(
        self,
        app: ASGIApp,
        per_minute: int,
        per_day: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._app = app
        self._windows = (_Window(per_minute, MINUTE_S), _Window(per_day, DAY_S))
        self._clock = clock

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            await self._app(scope, receive, send)
            return
        now = self._clock()
        full = [w for w in self._windows if w.is_full(now)]
        if full:
            response = Response(
                "A demonstração atingiu o limite de uso por agora. Tente mais tarde.",
                status_code=429,
                headers={"Retry-After": str(min(w.seconds for w in full))},
                media_type="text/plain; charset=utf-8",
            )
            await response(scope, receive, send)
            return
        for window in self._windows:
            window.record(now)
        await self._app(scope, receive, send)
