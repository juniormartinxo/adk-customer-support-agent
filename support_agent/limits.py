"""Orçamento de uso: quantas requisições à API por minuto e por dia.

Dois níveis. O do servidor inteiro protege o saldo pré-pago do modelo seja quem
for. O por visitante, pelo IP, impede que uma pessoa só gaste o orçamento de
todos; ele só liga quando o IP é confiável, isto é, quando o servidor só aceita
requisições vindas do Worker (PROXY_SECRET, decisão 47). Sem isso, quem chama o
endereço run.app direto escreve o IP que quiser.
"""

from __future__ import annotations

import ipaddress
import time
from collections import OrderedDict, deque
from collections.abc import Callable

from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

MINUTE_S = 60
DAY_S = 24 * 3600
# Quantos visitantes o servidor acompanha; o mais antigo sai primeiro.
MAX_VISITORS = 2000
VISITOR_HEADER = "x-visitor-ip"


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


def _visitor_key(ip: str) -> str:
    """IPv4 conta por endereço; IPv6, pelo bloco /64, que é o que uma conexão
    recebe do provedor. Contar por endereço IPv6 deixaria a pessoa trocar de
    endereço dentro do próprio bloco e escapar do limite."""
    try:
        address = ipaddress.ip_address(ip.strip())
    except ValueError:
        return ip
    if address.version == 6:
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return str(address)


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
        per_visitor: tuple[int, int] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """per_visitor: (por minuto, por dia) de cada IP, ou None para desligar."""
        self._app = app
        self._windows = (_Window(per_minute, MINUTE_S), _Window(per_day, DAY_S))
        self._per_visitor = per_visitor
        self._visitors: OrderedDict[str, tuple[_Window, _Window]] = OrderedDict()
        self._clock = clock

    def _visitor_windows(self, scope: Scope) -> tuple[_Window, ...]:
        if self._per_visitor is None:
            return ()
        ip = _visitor_key(Headers(scope=scope).get(VISITOR_HEADER, "")[:64])
        if not ip:
            return ()
        if ip not in self._visitors:
            per_minute, per_day = self._per_visitor
            self._visitors[ip] = (_Window(per_minute, MINUTE_S), _Window(per_day, DAY_S))
            while len(self._visitors) > MAX_VISITORS:
                self._visitors.popitem(last=False)
        self._visitors.move_to_end(ip)
        return self._visitors[ip]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            await self._app(scope, receive, send)
            return
        now = self._clock()
        windows = self._windows + self._visitor_windows(scope)
        full = [w for w in windows if w.is_full(now)]
        if full:
            response = Response(
                "A demonstração atingiu o limite de uso por agora. Tente mais tarde.",
                status_code=429,
                headers={"Retry-After": str(min(w.seconds for w in full))},
                media_type="text/plain; charset=utf-8",
            )
            await response(scope, receive, send)
            return
        for window in windows:
            window.record(now)
        await self._app(scope, receive, send)
