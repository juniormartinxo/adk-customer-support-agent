"""API corporativa de mentira da LogiBR: pedidos e reembolsos.

Faz o papel do sistema que o agente consulta. Guarda tudo em memória e gera os
pedidos com datas relativas ao dia de hoje, para os cenários não vencerem.

Rodar: uv run python -m api_mock  (porta 8001; logs em JSON)

Falhas simuladas, lidas do ambiente a cada requisição (frações de 0 a 1):
  MOCK_TAXA_5XX      responde 503 sem processar
  MOCK_TAXA_429      responde 429 com Retry-After, sem processar
  MOCK_TAXA_TIMEOUT  processa e só então segura a resposta por
                     MOCK_ATRASO_TIMEOUT_S segundos (o caso em que o cliente
                     desiste, mas o servidor já gravou)
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import secrets
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from atendimento.observabilidade import CABECALHO_CORRELATION_ID, conversa
from atendimento.relogio import hoje as hoje_no_brasil

logger = logging.getLogger(__name__)


class ReembolsoEntrada(BaseModel):
    pedido_id: str
    motivo: str = Field(min_length=1, max_length=500)
    # Decimal entra e sai do JSON como texto: dinheiro nunca passa por float.
    valor: Decimal = Field(gt=0, decimal_places=2)


def pedidos_semente(hoje: date) -> dict[str, dict[str, Any]]:
    """Um pedido para cada caminho da regra de reembolso. Pessoas e dados fictícios."""

    def dia(n: int) -> str:
        return (hoje + timedelta(days=n)).isoformat()

    def pedido(pedido_id: str, nome: str, cpf: str, **campos: Any) -> dict[str, Any]:
        usuario = nome.split()[0].lower()
        base = {
            "pedido_id": pedido_id,
            "avaria_informada_em": None,
            "reembolso_id": None,
            "destinatario": {
                "nome": nome,
                "cpf": cpf,
                "email": f"{usuario}@exemplo.com.br",
                "telefone": f"(11) 9{pedido_id[-4:]}-{pedido_id[-4:]}",
                "cidade": "São Paulo/SP",
            },
        }
        return base | campos

    pedidos = [
        # Entregue há 3 dias, com 8 dias de atraso: reembolso do frete.
        pedido(
            "LBR-1001",
            "Ana Souza",
            "111.444.777-35",
            status="entregue",
            prazo_entrega=dia(-11),
            data_entrega=dia(-3),
            valor_frete="89.90",
            valor_declarado="1200.00",
        ),
        # Entregue no prazo: sem reembolso.
        pedido(
            "LBR-1002",
            "Bruno Lima",
            "222.555.888-46",
            status="entregue",
            prazo_entrega=dia(-5),
            data_entrega=dia(-5),
            valor_frete="45.00",
            valor_declarado="300.00",
        ),
        # Extraviado, com valor declarado acima do teto.
        pedido(
            "LBR-1003",
            "Carla Dias",
            "333.666.999-57",
            status="extraviado",
            prazo_entrega=dia(-20),
            data_entrega=None,
            valor_frete="120.00",
            valor_declarado="7500.00",
        ),
        # Em trânsito, dentro do prazo.
        pedido(
            "LBR-1004",
            "Diego Alves",
            "444.777.000-68",
            status="em_transito",
            prazo_entrega=dia(2),
            data_entrega=None,
            valor_frete="60.00",
            valor_declarado="450.00",
        ),
        # Avaria informada 2 dias depois da entrega.
        pedido(
            "LBR-1005",
            "Elisa Rocha",
            "555.888.111-79",
            status="entregue",
            prazo_entrega=dia(-4),
            data_entrega=dia(-4),
            avaria_informada_em=dia(-2),
            valor_frete="75.50",
            valor_declarado="640.00",
        ),
        # Atrasou, mas a entrega foi há 45 dias: prazo de solicitação encerrado.
        pedido(
            "LBR-1006",
            "Fábio Nunes",
            "666.999.222-80",
            status="entregue",
            prazo_entrega=dia(-55),
            data_entrega=dia(-45),
            valor_frete="99.00",
            valor_declarado="800.00",
        ),
        # Já reembolsado.
        pedido(
            "LBR-1007",
            "Gabriela Melo",
            "777.000.333-91",
            status="extraviado",
            prazo_entrega=dia(-25),
            data_entrega=None,
            valor_frete="110.00",
            valor_declarado="900.00",
            reembolso_id="RMB-0001",
        ),
    ]
    return {p["pedido_id"]: p for p in pedidos}


def _taxa(nome: str) -> float:
    try:
        return min(max(float(os.environ.get(nome, "0")), 0.0), 1.0)
    except ValueError:
        return 0.0


# Quantas conversas a API guarda quando os dados são separados por conversa.
LIMITE_DE_CONVERSAS = 500


@dataclass
class _Estado:
    reembolsos_por_chave: dict[str, dict[str, Any]] = field(default_factory=dict)
    reembolso_por_pedido: dict[str, str] = field(default_factory=dict)


def criar_app(token: str | None = None, hoje: Callable[[], date] = hoje_no_brasil) -> FastAPI:
    token = token or os.environ.get("API_TOKEN", "")
    if not token:
        raise RuntimeError("Defina API_TOKEN para subir a API mock")

    app = FastAPI(title="LogiBR API (mock)")
    estados: OrderedDict[str, _Estado] = OrderedDict()

    def estado_da_requisicao(request: Request) -> _Estado:
        # Por padrão o estado é um só, como em um banco de verdade. Com
        # MOCK_DADOS_POR_CONVERSA=true, cada conversa enxerga a própria cópia
        # dos pedidos: em uma demonstração pública, o reembolso que um visitante
        # abre não muda o exemplo do visitante seguinte.
        chave = ""
        if os.environ.get("MOCK_DADOS_POR_CONVERSA", "").strip().lower() == "true":
            chave = (request.headers.get(CABECALHO_CORRELATION_ID) or "")[:64]
        if chave not in estados:
            estados[chave] = _Estado()
            while len(estados) > LIMITE_DE_CONVERSAS:
                estados.popitem(last=False)
        return estados[chave]

    # Como valor padrão, e não em Annotated: com as anotações adiadas deste
    # módulo, o FastAPI não enxergaria uma função local dentro da anotação.
    estado_injetado = Depends(estado_da_requisicao)

    def exigir_token(authorization: Annotated[str | None, Header()] = None) -> None:
        esquema, _, recebido = (authorization or "").partition(" ")
        # compare_digest: comparação em tempo constante, sem vazar o token pelo relógio.
        if esquema.lower() != "bearer" or not secrets.compare_digest(
            recebido.encode(), token.encode()
        ):
            raise HTTPException(
                status_code=401,
                detail="token ausente ou inválido",
                headers={"WWW-Authenticate": "Bearer"},
            )

    def buscar_pedido(pedido_id: str, estado: _Estado) -> dict[str, Any]:
        pedido = pedidos_semente(hoje()).get(pedido_id)
        if pedido is None:
            raise HTTPException(status_code=404, detail="pedido não encontrado")
        if pedido_id in estado.reembolso_por_pedido:
            pedido["reembolso_id"] = estado.reembolso_por_pedido[pedido_id]
        return pedido

    @app.middleware("http")
    async def injetar_falhas(request: Request, call_next):
        if request.url.path == "/healthz":
            return await call_next(request)

        # Um sorteio só, repartido em faixas: 5xx, depois 429, depois timeout.
        sorteio = random.random()  # noqa: S311 - simulação de falha, não é segurança
        limite_5xx = _taxa("MOCK_TAXA_5XX")
        limite_429 = limite_5xx + _taxa("MOCK_TAXA_429")
        limite_timeout = limite_429 + _taxa("MOCK_TAXA_TIMEOUT")

        if sorteio < limite_5xx:
            return JSONResponse({"detail": "falha simulada"}, status_code=503)
        if sorteio < limite_429:
            return JSONResponse(
                {"detail": "limite de requisições simulado"},
                status_code=429,
                headers={"Retry-After": "1"},
            )

        resposta = await call_next(request)
        if sorteio < limite_timeout:
            await asyncio.sleep(float(os.environ.get("MOCK_ATRASO_TIMEOUT_S", "10")))
        return resposta

    # Declarado por último, este middleware é o mais externo: registra também
    # as respostas de falha simulada.
    @app.middleware("http")
    async def registrar_requisicao(request: Request, call_next):
        inicio = time.perf_counter()
        # O id vem de fora: é truncado antes de ir para o log.
        recebido = request.headers.get(CABECALHO_CORRELATION_ID)
        with conversa(recebido[:64] if recebido else None):
            resposta = await call_next(request)
            logger.info(
                "requisição atendida",
                extra={
                    "metodo": request.method,
                    "caminho": request.url.path,
                    "status": resposta.status_code,
                    "duracao_ms": round((time.perf_counter() - inicio) * 1000, 1),
                },
            )
        return resposta

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/pedidos/{pedido_id}", dependencies=[Depends(exigir_token)])
    def consultar_pedido(pedido_id: str, estado: _Estado = estado_injetado) -> dict[str, Any]:
        return buscar_pedido(pedido_id, estado)

    @app.post("/reembolsos", status_code=201, dependencies=[Depends(exigir_token)])
    def abrir_reembolso(
        entrada: ReembolsoEntrada,
        response: Response,
        idempotency_key: Annotated[str | None, Header()] = None,
        estado: _Estado = estado_injetado,
    ) -> dict[str, Any]:
        if not idempotency_key:
            raise HTTPException(status_code=400, detail="cabeçalho Idempotency-Key obrigatório")

        pedido_enviado = entrada.model_dump(mode="json")
        anterior = estado.reembolsos_por_chave.get(idempotency_key)
        if anterior is not None:
            if anterior["pedido_enviado"] != pedido_enviado:
                raise HTTPException(
                    status_code=422,
                    detail="Idempotency-Key já usada com outro conteúdo",
                )
            # Repetição da mesma requisição: devolve o que já foi gravado.
            response.status_code = 200
            response.headers["Idempotent-Replay"] = "true"
            return anterior["reembolso"]

        pedido = buscar_pedido(entrada.pedido_id, estado)
        if pedido["reembolso_id"]:
            raise HTTPException(
                status_code=409,
                detail=f"pedido já tem o reembolso {pedido['reembolso_id']}",
            )

        reembolso = {
            "reembolso_id": f"RMB-{len(estado.reembolsos_por_chave) + 2:04d}",
            "pedido_id": entrada.pedido_id,
            "valor": pedido_enviado["valor"],
            "motivo": entrada.motivo,
            "status": "aberto",
        }
        estado.reembolsos_por_chave[idempotency_key] = {
            "pedido_enviado": pedido_enviado,
            "reembolso": reembolso,
        }
        estado.reembolso_por_pedido[entrada.pedido_id] = reembolso["reembolso_id"]
        return reembolso

    return app
