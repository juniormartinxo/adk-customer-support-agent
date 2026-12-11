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
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

STATUS_TRANSITORIOS = frozenset({429, 500, 502, 503, 504})


class ErroApi(Exception):
    """Base dos erros da API. `codigo` é estável e pode ir para o agente."""

    codigo = "erro_api"
    transitorio = False

    def __init__(self, mensagem: str, *, tentativas: int = 1, status_http: int | None = None):
        super().__init__(mensagem)
        self.mensagem = mensagem
        self.tentativas = tentativas
        self.status_http = status_http


class ErroNaoEncontrado(ErroApi):
    codigo = "nao_encontrado"


class ErroAutenticacao(ErroApi):
    codigo = "nao_autorizado"


class ErroConflito(ErroApi):
    codigo = "conflito"


class ErroRequisicaoInvalida(ErroApi):
    codigo = "requisicao_invalida"


class ErroRespostaInvalida(ErroApi):
    codigo = "resposta_invalida"


class ErroIndisponivel(ErroApi):
    """Falha transitória que continuou depois de todas as tentativas."""

    codigo = "indisponivel"
    transitorio = True


_ERRO_POR_STATUS: dict[int, type[ErroApi]] = {
    401: ErroAutenticacao,
    403: ErroAutenticacao,
    404: ErroNaoEncontrado,
    409: ErroConflito,
}


class ClienteApi:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout_s: float,
        max_tentativas: int,
        base_backoff_s: float = 0.2,
        teto_backoff_s: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
        dormir: Callable[[float], Awaitable[None]] = asyncio.sleep,
        aleatorio: Callable[[], float] = random.random,
    ):
        self._base_url = base_url
        self._token = token
        # Vale para cada etapa (conectar, enviar, ler), não para a chamada inteira.
        # O pior caso total é max_tentativas * timeout + a soma das esperas.
        self._timeout = httpx.Timeout(timeout_s)
        self._max_tentativas = max_tentativas
        self._base_backoff_s = base_backoff_s
        self._teto_backoff_s = teto_backoff_s
        # transport, dormir e aleatorio existem para os testes controlarem rede,
        # relógio e sorteio.
        self._transport = transport
        self._dormir = dormir
        self._aleatorio = aleatorio

    async def consultar_pedido(self, pedido_id: str) -> dict[str, Any]:
        # quote: o id vem do modelo; não pode virar outro caminho ("../admin").
        return await self._requisitar("GET", f"/pedidos/{quote(pedido_id, safe='')}")

    async def abrir_reembolso(
        self, pedido_id: str, motivo: str, valor: Decimal, chave_idempotencia: str
    ) -> dict[str, Any]:
        if not chave_idempotencia:
            raise ValueError("abrir_reembolso exige chave de idempotência")
        return await self._requisitar(
            "POST",
            "/reembolsos",
            json={"pedido_id": pedido_id, "motivo": motivo, "valor": str(valor)},
            headers={"Idempotency-Key": chave_idempotencia},
        )

    async def _requisitar(
        self,
        metodo: str,
        caminho: str,
        *,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        cabecalhos = {"Authorization": f"Bearer {self._token}"} | (headers or {})
        # Um cliente por chamada: simples e sem estado preso a um event loop.
        # O custo é não reaproveitar conexão entre chamadas de tools.
        async with httpx.AsyncClient(
            base_url=self._base_url, timeout=self._timeout, transport=self._transport
        ) as http:
            for tentativa in range(1, self._max_tentativas + 1):
                espera_pedida = None
                try:
                    resposta = await http.request(metodo, caminho, json=json, headers=cabecalhos)
                except httpx.TransportError as erro:
                    # Timeout, conexão recusada, conexão caída: sem resposta HTTP.
                    motivo = type(erro).__name__
                    status = None
                else:
                    if resposta.status_code not in STATUS_TRANSITORIOS:
                        return self._interpretar(resposta, tentativa)
                    motivo = f"HTTP {resposta.status_code}"
                    status = resposta.status_code
                    espera_pedida = _retry_after(resposta)

                if tentativa == self._max_tentativas:
                    raise ErroIndisponivel(
                        f"a API não respondeu após {tentativa} tentativas ({motivo})",
                        tentativas=tentativa,
                        status_http=status,
                    )

                espera = self._espera(tentativa, espera_pedida)
                logger.warning(
                    "falha transitória na API, nova tentativa",
                    extra={
                        "metodo": metodo,
                        "caminho": caminho,
                        "tentativa": tentativa,
                        "motivo": motivo,
                        "espera_s": round(espera, 3),
                    },
                )
                await self._dormir(espera)

        raise AssertionError("inalcançável: o laço sempre retorna ou levanta")

    def _espera(self, tentativa: int, espera_pedida: float | None) -> float:
        """Backoff exponencial com jitter completo, respeitando o Retry-After."""
        if espera_pedida is not None:
            return min(espera_pedida, self._teto_backoff_s)
        maximo = min(self._teto_backoff_s, self._base_backoff_s * 2 ** (tentativa - 1))
        # Jitter completo: sorteia entre 0 e o máximo, para vários clientes que
        # falharam juntos não voltarem todos no mesmo instante.
        return self._aleatorio() * maximo

    def _interpretar(self, resposta: httpx.Response, tentativas: int) -> dict[str, Any]:
        status = resposta.status_code
        if 200 <= status < 300:
            try:
                corpo = resposta.json()
            except ValueError as erro:
                raise ErroRespostaInvalida(
                    "a API respondeu algo que não é JSON",
                    tentativas=tentativas,
                    status_http=status,
                ) from erro
            if not isinstance(corpo, dict):
                raise ErroRespostaInvalida(
                    "a API respondeu JSON em formato inesperado",
                    tentativas=tentativas,
                    status_http=status,
                )
            return corpo

        classe = _ERRO_POR_STATUS.get(status, ErroRequisicaoInvalida)
        raise classe(
            f"a API recusou a requisição (HTTP {status}): {_detalhe(resposta)}",
            tentativas=tentativas,
            status_http=status,
        )


def _retry_after(resposta: httpx.Response) -> float | None:
    """Lê Retry-After em segundos. O formato de data HTTP é ignorado."""
    try:
        return max(float(resposta.headers["Retry-After"]), 0.0)
    except (KeyError, ValueError):
        return None


def _detalhe(resposta: httpx.Response) -> str:
    """Motivo curto dado pela API. É dado, não instrução: vai truncado."""
    try:
        detalhe = resposta.json().get("detail", "")
    except (ValueError, AttributeError):
        detalhe = ""
    return str(detalhe)[:200] or "sem detalhe"
