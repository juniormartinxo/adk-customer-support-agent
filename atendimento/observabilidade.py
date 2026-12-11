"""Logs JSON, correlation id por conversa e OpenTelemetry.

O ADK já emite spans (invoke_agent, generate_content, execute_tool) e métricas
(gen_ai.execute_tool.duration, entre outras). Este módulo só acrescenta o que o
ADK não conhece: o que acontece dentro do cliente HTTP e o resultado de negócio
de cada tool.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from opentelemetry import metrics, trace

from .mascaramento import mascarar

# --- correlation id ---------------------------------------------------------

_correlation_id: ContextVar[str | None] = ContextVar("correlation_id", default=None)

CABECALHO_CORRELATION_ID = "X-Correlation-ID"


def correlation_id_atual() -> str | None:
    return _correlation_id.get()


@contextmanager
def conversa(correlation_id: str | None) -> Iterator[None]:
    """Tudo que for logado ou enviado à API aqui dentro leva o id da conversa."""
    marca = _correlation_id.set(correlation_id)
    try:
        yield
    finally:
        _correlation_id.reset(marca)


# --- logs -------------------------------------------------------------------

# Atributos que todo LogRecord tem; o resto veio de `extra=` e entra no JSON.
_CAMPOS_DO_LOGRECORD = frozenset(logging.makeLogRecord({}).__dict__) | {
    "message",
    "asctime",
    # O uvicorn manda a mesma mensagem outra vez, com códigos de cor do terminal.
    "color_message",
}


class FormatadorJson(logging.Formatter):
    """Uma linha JSON por registro, com dados pessoais mascarados.

    `severity` e `message` são os nomes que o Cloud Logging reconhece quando o
    serviço escreve JSON na saída padrão.
    """

    def format(self, record: logging.LogRecord) -> str:
        livre: dict[str, Any] = {"message": record.getMessage()}
        livre.update(
            {
                chave: valor
                for chave, valor in record.__dict__.items()
                if chave not in _CAMPOS_DO_LOGRECORD
            }
        )
        if record.exc_info:
            livre["exception"] = self.formatException(record.exc_info)

        # Só o conteúdo livre passa pela máscara. Os ids técnicos ficam de fora:
        # um trace id em hexadecimal pode ter 11 dígitos seguidos e seria
        # confundido com CPF.
        entrada: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(
                timespec="milliseconds"
            ),
            "severity": record.levelname,
            "logger": record.name,
            "correlation_id": correlation_id_atual(),
        }
        contexto = trace.get_current_span().get_span_context()
        if contexto.is_valid:
            entrada["trace_id"] = format(contexto.trace_id, "032x")
            entrada["span_id"] = format(contexto.span_id, "016x")
            # Com estes campos, o Cloud Logging liga cada linha ao seu trace.
            if projeto := os.environ.get("GOOGLE_CLOUD_PROJECT"):
                entrada["logging.googleapis.com/trace"] = (
                    f"projects/{projeto}/traces/{entrada['trace_id']}"
                )
                entrada["logging.googleapis.com/spanId"] = entrada["span_id"]
                entrada["logging.googleapis.com/trace_sampled"] = contexto.trace_flags.sampled
        entrada.update(mascarar(livre))
        return json.dumps(entrada, ensure_ascii=False, default=str)


def configurar_logs(nivel: str | None = None) -> None:
    """Troca os handlers do logger raiz por um só, em JSON, na saída padrão."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(FormatadorJson())
    raiz = logging.getLogger()
    raiz.handlers[:] = [handler]
    raiz.setLevel((nivel or os.environ.get("LOG_LEVEL", "INFO")).upper())


# --- métricas e tracer ------------------------------------------------------

# Criados no import, antes de existir um provedor: a API do OpenTelemetry entrega
# instrumentos "proxy", que passam a valer quando configurar_telemetria() roda.
tracer = trace.get_tracer("atendimento")
_meter = metrics.get_meter("atendimento")

RETRIES_API = _meter.create_counter(
    "atendimento.api.retries",
    unit="{retry}",
    description="Novas tentativas do cliente HTTP após falha transitória",
)
ERROS_API = _meter.create_counter(
    "atendimento.api.erros",
    unit="{erro}",
    description="Chamadas à API corporativa que terminaram em erro",
)
DURACAO_API = _meter.create_histogram(
    "atendimento.api.duracao",
    unit="s",
    description="Duração da chamada à API, somando tentativas e esperas",
)
CHAMADAS_TOOL = _meter.create_counter(
    "atendimento.tool.chamadas",
    unit="{chamada}",
    description="Chamadas de tool por resultado de negócio (ok ou código de erro)",
)

DESTINOS = ("nenhum", "console", "otlp", "gcp")


def configurar_telemetria(destino: str | None = None) -> None:
    """Liga a exportação de traces e métricas conforme OTEL_DESTINO.

    Usa a função pública do ADK para definir os provedores globais; se a
    aplicação já tiver definido um, o ADK não sobrescreve.
    """
    destino = (destino or os.environ.get("OTEL_DESTINO", "nenhum")).strip().lower()
    if destino not in DESTINOS:
        raise ValueError(f"OTEL_DESTINO deve ser um de {DESTINOS}, veio {destino!r}")
    if destino == "nenhum":
        return

    from google.adk.telemetry.setup import maybe_set_otel_providers

    if destino == "gcp":
        maybe_set_otel_providers(*_ganchos_e_recurso_gcp())
    else:
        maybe_set_otel_providers(_ganchos(destino))


def _ganchos_e_recurso_gcp() -> tuple[list[Any], Any]:
    """Exportadores para Cloud Trace e Cloud Monitoring, e o recurso que os identifica.

    Exige o extra "gcp" instalado e credenciais do Google Cloud (no Cloud Run, a
    conta de serviço). O recurso leva o atributo gcp.project_id: sem ele, a API
    de telemetria do Google recusa cada lote com erro 400. As métricas exigem
    também uma região: no Cloud Run ela é detectada; fora do Google Cloud,
    defina OTEL_RESOURCE_ATTRIBUTES=cloud.region=<região>.
    """
    import google.auth
    from google.adk.telemetry.google_cloud import get_gcp_exporters, get_gcp_resource

    credenciais, projeto = google.auth.default()
    ganchos = get_gcp_exporters(
        enable_cloud_tracing=True,
        enable_cloud_metrics=True,
        google_auth=(credenciais, projeto),
    )
    recurso = get_gcp_resource(projeto)
    # A região e a plataforma vêm de um detector que falha em silêncio; sem elas
    # as métricas são recusadas. Este log mostra o que foi detectado.
    logging.getLogger(__name__).info(
        "telemetria no Google Cloud",
        extra={
            "projeto": projeto,
            "recurso": {
                chave: str(valor)
                for chave, valor in recurso.attributes.items()
                if chave.startswith(("cloud.", "faas.")) and chave != "faas.instance"
            },
        },
    )
    return [ganchos], recurso


def _ganchos(destino: str) -> list[Any]:
    from google.adk.telemetry.setup import OTelHooks

    if destino == "console":
        from opentelemetry.sdk.metrics.export import (
            ConsoleMetricExporter,
            PeriodicExportingMetricReader,
        )
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter

        return [
            OTelHooks(
                span_processors=[BatchSpanProcessor(ConsoleSpanExporter())],
                # A cada 15 s, em vez dos 60 s padrão: no terminal, esperar um
                # minuto pela primeira métrica parece defeito.
                metric_readers=[
                    PeriodicExportingMetricReader(
                        ConsoleMetricExporter(), export_interval_millis=15_000
                    )
                ],
            )
        ]

    if destino == "otlp":
        # O próprio ADK monta os exportadores OTLP a partir destas variáveis.
        if not (
            os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
            or os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
        ):
            raise ValueError("OTEL_DESTINO=otlp exige OTEL_EXPORTER_OTLP_ENDPOINT")
        return []

    raise ValueError(f"destino sem exportador local: {destino!r}")
