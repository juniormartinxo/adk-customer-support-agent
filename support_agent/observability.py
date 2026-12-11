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

from .masking import mask

# --- correlation id ---------------------------------------------------------

_correlation_id: ContextVar[str | None] = ContextVar("correlation_id", default=None)

CORRELATION_ID_HEADER = "X-Correlation-ID"


def current_correlation_id() -> str | None:
    return _correlation_id.get()


@contextmanager
def conversation(correlation_id: str | None) -> Iterator[None]:
    """Tudo que for logado ou enviado à API aqui dentro leva o id da conversa."""
    reset_token = _correlation_id.set(correlation_id)
    try:
        yield
    finally:
        _correlation_id.reset(reset_token)


# --- logs -------------------------------------------------------------------

# Atributos que todo LogRecord tem; o resto veio de `extra=` e entra no JSON.
_LOGRECORD_FIELDS = frozenset(logging.makeLogRecord({}).__dict__) | {
    "message",
    "asctime",
    # O uvicorn manda a mesma mensagem outra vez, com códigos de cor do terminal.
    "color_message",
}


class JsonFormatter(logging.Formatter):
    """Uma linha JSON por registro, com dados pessoais mascarados.

    `severity` e `message` são os nomes que o Cloud Logging reconhece quando o
    serviço escreve JSON na saída padrão.
    """

    def format(self, record: logging.LogRecord) -> str:
        free_form: dict[str, Any] = {"message": record.getMessage()}
        free_form.update(
            {key: value for key, value in record.__dict__.items() if key not in _LOGRECORD_FIELDS}
        )
        if record.exc_info:
            free_form["exception"] = self.formatException(record.exc_info)

        # Só o conteúdo livre passa pela máscara. Os ids técnicos ficam de fora:
        # um trace id em hexadecimal pode ter 11 dígitos seguidos e seria
        # confundido com CPF.
        entry: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(
                timespec="milliseconds"
            ),
            "severity": record.levelname,
            "logger": record.name,
            "correlation_id": current_correlation_id(),
        }
        span_context = trace.get_current_span().get_span_context()
        if span_context.is_valid:
            entry["trace_id"] = format(span_context.trace_id, "032x")
            entry["span_id"] = format(span_context.span_id, "016x")
            # Com estes campos, o Cloud Logging liga cada linha ao seu trace.
            if project := os.environ.get("GOOGLE_CLOUD_PROJECT"):
                entry["logging.googleapis.com/trace"] = (
                    f"projects/{project}/traces/{entry['trace_id']}"
                )
                entry["logging.googleapis.com/spanId"] = entry["span_id"]
                entry["logging.googleapis.com/trace_sampled"] = span_context.trace_flags.sampled
        entry.update(mask(free_form))
        return json.dumps(entry, ensure_ascii=False, default=str)


def configure_logging(level: str | None = None) -> None:
    """Troca os handlers do logger raiz por um só, em JSON, na saída padrão."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel((level or os.environ.get("LOG_LEVEL", "INFO")).upper())


# --- métricas e tracer ------------------------------------------------------

# Criados no import, antes de existir um provedor: a API do OpenTelemetry entrega
# instrumentos "proxy", que passam a valer quando configure_telemetry() roda.
tracer = trace.get_tracer("support_agent")
_meter = metrics.get_meter("support_agent")

API_RETRIES = _meter.create_counter(
    "support_agent.api.retries",
    unit="{retry}",
    description="HTTP client retries after a transient failure",
)
API_ERRORS = _meter.create_counter(
    "support_agent.api.errors",
    unit="{error}",
    description="Corporate API calls that ended in error",
)
API_DURATION = _meter.create_histogram(
    "support_agent.api.duration",
    unit="s",
    description="Duration of the API call, including retries and waits",
)
TOOL_CALLS = _meter.create_counter(
    "support_agent.tool.calls",
    unit="{call}",
    description="Tool calls by business result (ok or error code)",
)

DESTINATIONS = ("none", "console", "otlp", "gcp")


def configure_telemetry(destination: str | None = None) -> None:
    """Liga a exportação de traces e métricas conforme OTEL_DESTINATION.

    Usa a função pública do ADK para definir os provedores globais; se a
    aplicação já tiver definido um, o ADK não sobrescreve.
    """
    destination = (destination or os.environ.get("OTEL_DESTINATION", "none")).strip().lower()
    if destination not in DESTINATIONS:
        raise ValueError(f"OTEL_DESTINATION must be one of {DESTINATIONS}, got {destination!r}")
    if destination == "none":
        return

    from google.adk.telemetry.setup import maybe_set_otel_providers

    if destination == "gcp":
        maybe_set_otel_providers(*_gcp_hooks_and_resource())
    else:
        maybe_set_otel_providers(_hooks(destination))


def _gcp_hooks_and_resource() -> tuple[list[Any], Any]:
    """Exportadores para Cloud Trace e Cloud Monitoring, e o recurso que os identifica.

    Exige o extra "gcp" instalado e credenciais do Google Cloud (no Cloud Run, a
    conta de serviço). O recurso leva o atributo gcp.project_id: sem ele, a API
    de telemetria do Google recusa cada lote com erro 400. As métricas exigem
    também uma região: no Cloud Run ela é detectada; fora do Google Cloud,
    defina OTEL_RESOURCE_ATTRIBUTES=cloud.region=<região>.
    """
    import google.auth
    from google.adk.telemetry.google_cloud import get_gcp_exporters, get_gcp_resource

    credentials, project = google.auth.default()
    hooks = get_gcp_exporters(
        enable_cloud_tracing=True,
        enable_cloud_metrics=True,
        google_auth=(credentials, project),
    )
    resource = get_gcp_resource(project)
    # A região e a plataforma vêm de um detector que falha em silêncio; sem elas
    # as métricas são recusadas. Este log mostra o que foi detectado.
    logging.getLogger(__name__).info(
        "telemetry on Google Cloud",
        extra={
            "project": project,
            "resource": {
                key: str(value)
                for key, value in resource.attributes.items()
                if key.startswith(("cloud.", "faas.")) and key != "faas.instance"
            },
        },
    )
    return [hooks], resource


def _hooks(destination: str) -> list[Any]:
    from google.adk.telemetry.setup import OTelHooks

    if destination == "console":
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

    if destination == "otlp":
        # O próprio ADK monta os exportadores OTLP a partir destas variáveis.
        if not (
            os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
            or os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
        ):
            raise ValueError("OTEL_DESTINATION=otlp requires OTEL_EXPORTER_OTLP_ENDPOINT")
        return []

    raise ValueError(f"destination without a local exporter: {destination!r}")
