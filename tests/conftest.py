import io
import json
import logging
import os
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
from dotenv import dotenv_values
from opentelemetry import metrics, trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from api_mock.main import create_app
from support_agent.observability import JsonFormatter

# A chave do Gemini pode estar em .env ou .env.local, na raiz do projeto. Só ela
# é lida: o resto do arquivo não entra no ambiente dos testes, e o modelo dos
# evals é o padrão fixado em config.py, a não ser que MODEL seja exportado.
_ROOT = Path(__file__).resolve().parent.parent
for _file in (".env.local", ".env"):
    _key = dotenv_values(_ROOT / _file).get("GOOGLE_API_KEY")
    if _key and not os.environ.get("GOOGLE_API_KEY"):
        os.environ["GOOGLE_API_KEY"] = _key

# Os provedores globais do OpenTelemetry só podem ser definidos uma vez por
# processo. Nos testes eles guardam tudo em memória.
_metric_reader = InMemoryMetricReader()
_span_exporter = InMemorySpanExporter()
metrics.set_meter_provider(MeterProvider(metric_readers=[_metric_reader]))
_tracer_provider = TracerProvider()
_tracer_provider.add_span_processor(SimpleSpanProcessor(_span_exporter))
trace.set_tracer_provider(_tracer_provider)


def pytest_collection_modifyitems(config, items):
    """Pula os testes que chamam o Gemini quando não há chave (caso do CI)."""
    if os.environ.get("GOOGLE_API_KEY"):
        return
    skip_marker = pytest.mark.skip(reason="sem GOOGLE_API_KEY: teste com modelo real não roda")
    for item in items:
        if "requires_api_key" in item.keywords:
            item.add_marker(skip_marker)


class MetricTotals:
    def total(self, name: str, **attributes) -> float:
        """Soma (ou contagem, em histograma) dos pontos com esses atributos."""
        data = _metric_reader.get_metrics_data()
        total = 0.0
        for resource in data.resource_metrics if data else []:
            for scope in resource.scope_metrics:
                for metric in scope.metrics:
                    if metric.name != name:
                        continue
                    for point in metric.data.data_points:
                        if attributes.items() <= dict(point.attributes).items():
                            total += getattr(point, "value", None) or getattr(point, "count", 0)
        return total


@pytest.fixture
def metric_totals() -> MetricTotals:
    return MetricTotals()


@pytest.fixture
def spans():
    _span_exporter.clear()
    return _span_exporter.get_finished_spans


@pytest.fixture
def logs_json():
    """Captura o que o formatador JSON escreveria e devolve já decodificado."""
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    previous_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield lambda: [json.loads(line) for line in output.getvalue().splitlines()]
    finally:
        root.removeHandler(handler)
        root.setLevel(previous_level)


class RunningMockApi:
    """A API mock de verdade, em uma porta local, para os testes do agente."""

    TOKEN = "token-de-teste"

    def __init__(self, url: str):
        self.url = url

    def order(self, order_id: str, customer: str = "CLI-0001") -> dict:
        response = httpx.get(
            f"{self.url}/orders/{order_id}",
            headers={"Authorization": f"Bearer {self.TOKEN}", "X-Customer-Id": customer},
            timeout=5,
        )
        return response.json()


@pytest.fixture
def api_mock(monkeypatch):
    """Sobe a API mock com uvicorn em uma thread e aponta o agente para ela."""
    for name in ("MOCK_5XX_RATE", "MOCK_429_RATE", "MOCK_TIMEOUT_RATE", "POLICIES_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    # Os testes usam o índice local. EVAL_POLICIES_BACKEND=vertex repete os testes
    # com o modelo real contra o Agent Search (exige VERTEX_SEARCH_DATASTORE,
    # credenciais do Google Cloud e o extra "gcp").
    if os.environ.get("EVAL_POLICIES_BACKEND"):
        monkeypatch.setenv("POLICIES_BACKEND", os.environ["EVAL_POLICIES_BACKEND"])

    server = uvicorn.Server(
        uvicorn.Config(
            create_app(token=RunningMockApi.TOKEN),
            host="127.0.0.1",
            port=0,
            log_config=None,
            access_log=False,
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("a API mock não subiu em 10 segundos")
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]

    api = RunningMockApi(f"http://127.0.0.1:{port}")
    monkeypatch.setenv("API_BASE_URL", api.url)
    monkeypatch.setenv("API_TOKEN", api.TOKEN)
    monkeypatch.setenv("API_MAX_ATTEMPTS", "2")
    try:
        yield api
    finally:
        server.should_exit = True
        thread.join(timeout=5)
