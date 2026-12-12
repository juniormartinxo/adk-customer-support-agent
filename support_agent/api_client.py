"""Cliente HTTP da API corporativa.

O que ele garante:
- timeout explícito em toda chamada (o httpx sem timeout esperaria para sempre);
- nova tentativa só para falha transitória (timeout, erro de rede, 429 e 5xx),
  com backoff exponencial, jitter e limite de tentativas;
- erro tipado: quem chama recebe uma exceção com código estável, nunca um
  httpx.HTTPStatusError cru nem um stack trace.

O POST de reembolso só pode ser repetido porque leva uma chave de idempotência:
se a resposta se perder depois de o servidor gravar, a segunda tentativa recebe o
mesmo reembolso em vez de criar outro.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any
from urllib.parse import quote

import httpx
from opentelemetry.trace import Span, SpanKind, StatusCode

from .observability import (
    API_DURATION,
    API_ERRORS,
    API_RETRIES,
    CORRELATION_ID_HEADER,
    current_correlation_id,
    tracer,
)

logger = logging.getLogger(__name__)

TRANSIENT_STATUSES = frozenset({429, 500, 502, 503, 504})


class ApiError(Exception):
    """Base dos erros da API. `code` é estável e pode ir para o agente."""

    code = "api_error"
    transient = False

    def __init__(self, message: str, *, attempts: int = 1, status_http: int | None = None):
        super().__init__(message)
        self.message = message
        self.attempts = attempts
        self.status_http = status_http


class NotFoundError(ApiError):
    code = "not_found"


class AuthenticationError(ApiError):
    code = "unauthorized"


class ConflictError(ApiError):
    code = "conflict"


class InvalidRequestError(ApiError):
    code = "invalid_request"


class InvalidResponseError(ApiError):
    code = "invalid_response"


class UnavailableError(ApiError):
    """Falha transitória que continuou depois de todas as tentativas."""

    code = "unavailable"
    transient = True


_ERROR_BY_STATUS: dict[int, type[ApiError]] = {
    401: AuthenticationError,
    403: AuthenticationError,
    404: NotFoundError,
    409: ConflictError,
}


# Quem é o cliente da conversa. Vem do servidor (estado da sessão), nunca do modelo.
CUSTOMER_ID_HEADER = "X-Customer-Id"


class ApiClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        customer_id: str | None = None,
        timeout_s: float,
        max_attempts: int,
        base_backoff_s: float = 0.2,
        backoff_cap_s: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rand: Callable[[], float] = random.random,
    ):
        self._base_url = base_url
        self._token = token
        self._customer_id = customer_id
        # Vale para cada etapa (conectar, enviar, ler), não para a chamada inteira.
        # O pior caso total é max_attempts * timeout + a soma das esperas.
        self._timeout = httpx.Timeout(timeout_s)
        self._max_attempts = max_attempts
        self._base_backoff_s = base_backoff_s
        self._backoff_cap_s = backoff_cap_s
        # transport, sleep e rand existem para os testes controlarem rede,
        # relógio e sorteio.
        self._transport = transport
        self._sleep = sleep
        self._rand = rand

    async def get_order(self, order_id: str) -> dict[str, Any]:
        # quote: o id vem do modelo; não pode virar outro caminho ("../admin").
        return await self._request(
            "get_order",
            "GET",
            "/orders/{order_id}",
            f"/orders/{quote(order_id, safe='')}",
        )

    async def open_refund(
        self, order_id: str, reason: str, amount: Decimal, idempotency_key: str
    ) -> dict[str, Any]:
        if not idempotency_key:
            raise ValueError("open_refund requires an idempotency key")
        return await self._request(
            "open_refund",
            "POST",
            "/refunds",
            "/refunds",
            json={"order_id": order_id, "reason": reason, "amount": str(amount)},
            headers={"Idempotency-Key": idempotency_key},
        )

    async def _request(
        self,
        operation: str,
        method: str,
        route: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Envolve a chamada em um span e registra duração e erro por operação.

        As métricas levam a operação e a rota com o parâmetro por nome
        ("/pedidos/{order_id}"), nunca o caminho real: evita cardinalidade alta
        e não põe id de pedido em métrica.
        """
        started_at = time.perf_counter()
        result = "ok"
        # record_exception=False: a mensagem do erro traz o detalhe dado pela API
        # e não deve ir parar no span.
        with tracer.start_as_current_span(
            f"{method} {route}",
            kind=SpanKind.CLIENT,
            attributes={"support_agent.operation": operation},
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            try:
                return await self._send_with_retries(operation, method, path, json, headers, span)
            except ApiError as error:
                result = error.code
                API_ERRORS.add(1, {"operation": operation, "code": error.code})
                span.set_status(StatusCode.ERROR, error.code)
                raise
            finally:
                API_DURATION.record(
                    time.perf_counter() - started_at, {"operation": operation, "result": result}
                )

    async def _send_with_retries(
        self,
        operation: str,
        method: str,
        path: str,
        json: dict[str, Any] | None,
        headers: dict[str, str] | None,
        span: Span,
    ) -> dict[str, Any]:
        request_headers = {"Authorization": f"Bearer {self._token}"} | (headers or {})
        if self._customer_id:
            request_headers[CUSTOMER_ID_HEADER] = self._customer_id
        if correlation_id := current_correlation_id():
            request_headers[CORRELATION_ID_HEADER] = correlation_id
        # Um cliente por chamada: simples e sem estado preso a um event loop.
        # O custo é não reaproveitar conexão entre chamadas de tools.
        async with httpx.AsyncClient(
            base_url=self._base_url, timeout=self._timeout, transport=self._transport
        ) as http:
            for attempt in range(1, self._max_attempts + 1):
                requested_wait = None
                try:
                    response = await http.request(method, path, json=json, headers=request_headers)
                except httpx.TransportError as error:
                    # Timeout, conexão recusada, conexão caída: sem resposta HTTP.
                    reason = type(error).__name__
                    label = "timeout" if isinstance(error, httpx.TimeoutException) else "network"
                    status = None
                else:
                    if response.status_code not in TRANSIENT_STATUSES:
                        span.set_attribute("support_agent.attempts", attempt)
                        return self._parse(response, attempt)
                    reason = f"HTTP {response.status_code}"
                    label = f"http_{response.status_code}"
                    status = response.status_code
                    requested_wait = _retry_after(response)

                if attempt == self._max_attempts:
                    span.set_attribute("support_agent.attempts", attempt)
                    raise UnavailableError(
                        f"a API não respondeu após {attempt} tentativas ({reason})",
                        attempts=attempt,
                        status_http=status,
                    )

                wait = self._wait(attempt, requested_wait)
                API_RETRIES.add(1, {"operation": operation, "reason": label})
                span.add_event("retry", {"attempt": attempt, "reason": label})
                logger.warning(
                    "transient API failure, retrying",
                    extra={
                        "operation": operation,
                        "attempt": attempt,
                        "reason": reason,
                        "wait_s": round(wait, 3),
                    },
                )
                await self._sleep(wait)

        raise AssertionError("unreachable: the loop always returns or raises")

    def _wait(self, attempt: int, requested_wait: float | None) -> float:
        """Backoff exponencial com jitter completo, respeitando o Retry-After."""
        if requested_wait is not None:
            return min(requested_wait, self._backoff_cap_s)
        maximum = min(self._backoff_cap_s, self._base_backoff_s * 2 ** (attempt - 1))
        # Jitter completo: sorteia entre 0 e o máximo, para vários clientes que
        # falharam juntos não voltarem todos no mesmo instante.
        return self._rand() * maximum

    def _parse(self, response: httpx.Response, attempts: int) -> dict[str, Any]:
        status = response.status_code
        if 200 <= status < 300:
            try:
                body = response.json()
            except ValueError as error:
                raise InvalidResponseError(
                    "a API respondeu algo que não é JSON",
                    attempts=attempts,
                    status_http=status,
                ) from error
            if not isinstance(body, dict):
                raise InvalidResponseError(
                    "a API respondeu JSON em formato inesperado",
                    attempts=attempts,
                    status_http=status,
                )
            return body

        error_class = _ERROR_BY_STATUS.get(status, InvalidRequestError)
        raise error_class(
            f"a API recusou a requisição (HTTP {status}): {_detail(response)}",
            attempts=attempts,
            status_http=status,
        )


def _retry_after(response: httpx.Response) -> float | None:
    """Lê Retry-After em segundos. O formato de data HTTP é ignorado."""
    try:
        return max(float(response.headers["Retry-After"]), 0.0)
    except (KeyError, ValueError):
        return None


def _detail(response: httpx.Response) -> str:
    """Motivo curto dado pela API. É dado, não instrução: vai truncado."""
    try:
        detail = response.json().get("detail", "")
    except (ValueError, AttributeError):
        detail = ""
    return str(detail)[:200] or "sem detalhe"
