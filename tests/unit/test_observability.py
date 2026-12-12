import logging
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

from api_mock.main import create_app
from support_agent.api_client import ApiClient, NotFoundError, UnavailableError
from support_agent.observability import (
    _hooks,
    configure_telemetry,
    conversation,
    current_correlation_id,
    tracer,
)

logger = logging.getLogger("test.observability")


# --- logs JSON e correlation id ---------------------------------------------


def test_log_is_json_with_the_fixed_fields(logs_json):
    logger.info("pedido consultado", extra={"order_id": "LBR-1001", "attempts": 2})

    (entry,) = logs_json()
    assert entry["severity"] == "INFO"
    assert entry["logger"] == "test.observability"
    assert entry["message"] == "pedido consultado"
    assert entry["order_id"] == "LBR-1001"
    assert entry["attempts"] == 2
    assert entry["correlation_id"] is None
    assert entry["timestamp"].endswith("+00:00")


def test_log_inside_a_conversation_carries_the_correlation_id(logs_json):
    with conversation("sessao-abc"):
        logger.info("dentro")
    logger.info("fora")

    inside, outside = logs_json()
    assert inside["correlation_id"] == "sessao-abc"
    assert outside["correlation_id"] is None
    assert current_correlation_id() is None


def test_log_masks_personal_data_in_message_extras_and_exception(logs_json):
    try:
        raise RuntimeError("falha ao avisar ana@exemplo.com")
    except RuntimeError:
        logger.exception(
            "cliente com CPF %s",
            "123.456.789-09",
            extra={"recipient": {"phone": "(11) 91234-5678"}},
        )

    (entry,) = logs_json()
    text = str(entry)
    assert "123.456.789-09" not in text
    assert "ana@exemplo.com" not in text
    assert "91234-5678" not in text
    assert entry["message"] == "cliente com CPF ***.***.***-09"
    assert entry["recipient"] == {"phone": "(**) *****-5678"}
    assert "a***@exemplo.com" in entry["exception"]


def test_log_inside_a_span_carries_the_unmasked_trace_id(logs_json):
    with tracer.start_as_current_span("teste") as span:
        logger.info("com trace")

    (entry,) = logs_json()
    assert entry["trace_id"] == format(span.get_span_context().trace_id, "032x")
    assert entry["span_id"] == format(span.get_span_context().span_id, "016x")


# --- cliente HTTP: cabeçalho, métricas e span -------------------------------


def scripted_client(*responses):
    queue = list(responses)
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        step = queue.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    async def sleep(_: float) -> None:
        return None

    api = ApiClient(
        "http://api.teste",
        "token-de-teste",
        timeout_s=1,
        max_attempts=3,
        transport=httpx.MockTransport(respond),
        sleep=sleep,
    )
    return api, requests


async def test_client_sends_the_conversation_correlation_id():
    api, requests = scripted_client(httpx.Response(200, json={}), httpx.Response(200, json={}))

    with conversation("sessao-abc"):
        await api.get_order("LBR-1001")
    await api.get_order("LBR-1001")

    assert requests[0].headers["X-Correlation-ID"] == "sessao-abc"
    assert "X-Correlation-ID" not in requests[1].headers


async def test_retries_become_a_metric_by_reason(metric_totals):
    before_503 = metric_totals.total("support_agent.api.retries", reason="http_503")
    before_timeout = metric_totals.total("support_agent.api.retries", reason="timeout")
    api, _ = scripted_client(
        httpx.Response(503), httpx.ReadTimeout("lento"), httpx.Response(200, json={})
    )

    await api.get_order("LBR-1001")

    assert metric_totals.total("support_agent.api.retries", reason="http_503") == before_503 + 1
    assert metric_totals.total("support_agent.api.retries", reason="timeout") == before_timeout + 1


async def test_errors_become_a_metric_by_code(metric_totals):
    before_404 = metric_totals.total("support_agent.api.errors", code="not_found")
    before_unavailable = metric_totals.total("support_agent.api.errors", code="unavailable")
    api, _ = scripted_client(httpx.Response(404), *[httpx.Response(503)] * 3)

    with pytest.raises(NotFoundError):
        await api.get_order("LBR-9999")
    with pytest.raises(UnavailableError):
        await api.get_order("LBR-1001")

    assert metric_totals.total("support_agent.api.errors", code="not_found") == before_404 + 1
    assert (
        metric_totals.total("support_agent.api.errors", code="unavailable")
        == before_unavailable + 1
    )


async def test_duration_is_recorded_by_operation_and_result(metric_totals):
    labels = {"operation": "get_order", "result": "ok"}
    before = metric_totals.total("support_agent.api.duration", **labels)
    api, _ = scripted_client(httpx.Response(200, json={}))

    await api.get_order("LBR-1001")

    assert metric_totals.total("support_agent.api.duration", **labels) == before + 1


async def test_call_span_has_route_without_id_attempts_and_retry_events(spans):
    api, _ = scripted_client(httpx.Response(503), httpx.Response(200, json={}))

    await api.get_order("LBR-1001")

    (span,) = spans()
    assert span.name == "GET /orders/{order_id}"
    assert span.attributes["support_agent.attempts"] == 2
    assert [event.name for event in span.events] == ["retry"]


async def test_error_span_does_not_keep_the_api_message(spans):
    api, _ = scripted_client(httpx.Response(404, json={"detail": "ana@exemplo.com"}))

    with pytest.raises(NotFoundError):
        await api.get_order("LBR-9999")

    (span,) = spans()
    assert span.status.description == "not_found"
    assert span.events == ()


# --- API mock ---------------------------------------------------------------


def test_mock_api_logs_the_request_with_the_received_correlation_id(logs_json):
    api = TestClient(create_app(token="t", today=lambda: date(2026, 12, 11)))

    api.get(
        "/orders/LBR-1001",
        headers={
            "Authorization": "Bearer t",
            "X-Correlation-ID": "sessao-abc",
            "X-Customer-Id": "CLI-0001",
        },
    )

    entry = next(r for r in logs_json() if r["message"] == "request served")
    assert entry["correlation_id"] == "sessao-abc"
    assert (entry["method"], entry["path"], entry["status"]) == (
        "GET",
        "/orders/LBR-1001",
        200,
    )


# --- configuração da telemetria ---------------------------------------------


def test_unknown_destination_is_rejected():
    with pytest.raises(ValueError, match="OTEL_DESTINATION"):
        configure_telemetry("datadog")


def test_destination_none_does_nothing():
    configure_telemetry("none")


def test_console_destination_builds_trace_and_metric_exporters():
    (hooks,) = _hooks("console")

    assert len(hooks.span_processors) == 1
    assert len(hooks.metric_readers) == 1


def test_otlp_destination_without_endpoint_is_rejected(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", raising=False)

    with pytest.raises(ValueError, match="OTEL_EXPORTER_OTLP_ENDPOINT"):
        configure_telemetry("otlp")


def test_on_gcp_the_log_carries_the_fields_linking_it_to_the_trace(logs_json, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "meu-projeto")
    with tracer.start_as_current_span("operation") as span:
        logging.getLogger("teste").info("dentro do span")

    (entry,) = logs_json()
    trace_id = format(span.get_span_context().trace_id, "032x")
    assert entry["logging.googleapis.com/trace"] == f"projects/meu-projeto/traces/{trace_id}"
    assert entry["logging.googleapis.com/spanId"] == entry["span_id"]
    assert entry["logging.googleapis.com/trace_sampled"] is True


def test_off_gcp_the_log_has_no_cloud_logging_fields(logs_json, monkeypatch):
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    with tracer.start_as_current_span("operation"):
        logging.getLogger("teste").info("dentro do span")

    (entry,) = logs_json()
    assert not [key for key in entry if key.startswith("logging.googleapis.com/")]
