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

from api_mock.main import criar_app
from atendimento.observabilidade import FormatadorJson

# A chave do Gemini pode estar em .env ou .env.local, na raiz do projeto. Só ela
# é lida: o resto do arquivo não entra no ambiente dos testes, e o modelo dos
# evals é o padrão fixado em config.py, a não ser que MODELO seja exportado.
_RAIZ = Path(__file__).resolve().parent.parent
for _arquivo in (".env.local", ".env"):
    _chave = dotenv_values(_RAIZ / _arquivo).get("GOOGLE_API_KEY")
    if _chave and not os.environ.get("GOOGLE_API_KEY"):
        os.environ["GOOGLE_API_KEY"] = _chave

# Os provedores globais do OpenTelemetry só podem ser definidos uma vez por
# processo. Nos testes eles guardam tudo em memória.
_leitor_de_metricas = InMemoryMetricReader()
_exportador_de_spans = InMemorySpanExporter()
metrics.set_meter_provider(MeterProvider(metric_readers=[_leitor_de_metricas]))
_provedor_de_traces = TracerProvider()
_provedor_de_traces.add_span_processor(SimpleSpanProcessor(_exportador_de_spans))
trace.set_tracer_provider(_provedor_de_traces)


def pytest_collection_modifyitems(config, items):
    """Pula os testes que chamam o Gemini quando não há chave (caso do CI)."""
    if os.environ.get("GOOGLE_API_KEY"):
        return
    pular = pytest.mark.skip(reason="sem GOOGLE_API_KEY: teste com modelo real não roda")
    for item in items:
        if "requer_chave_api" in item.keywords:
            item.add_marker(pular)


class Metricas:
    def total(self, nome: str, **atributos) -> float:
        """Soma (ou contagem, em histograma) dos pontos com esses atributos."""
        dados = _leitor_de_metricas.get_metrics_data()
        total = 0.0
        for recurso in dados.resource_metrics if dados else []:
            for escopo in recurso.scope_metrics:
                for metrica in escopo.metrics:
                    if metrica.name != nome:
                        continue
                    for ponto in metrica.data.data_points:
                        if atributos.items() <= dict(ponto.attributes).items():
                            total += getattr(ponto, "value", None) or getattr(ponto, "count", 0)
        return total


@pytest.fixture
def metricas() -> Metricas:
    return Metricas()


@pytest.fixture
def spans():
    _exportador_de_spans.clear()
    return _exportador_de_spans.get_finished_spans


@pytest.fixture
def logs_json():
    """Captura o que o formatador JSON escreveria e devolve já decodificado."""
    saida = io.StringIO()
    handler = logging.StreamHandler(saida)
    handler.setFormatter(FormatadorJson())
    raiz = logging.getLogger()
    nivel_anterior = raiz.level
    raiz.addHandler(handler)
    raiz.setLevel(logging.DEBUG)
    try:
        yield lambda: [json.loads(linha) for linha in saida.getvalue().splitlines()]
    finally:
        raiz.removeHandler(handler)
        raiz.setLevel(nivel_anterior)


class ApiMockNoAr:
    """A API mock de verdade, em uma porta local, para os testes do agente."""

    TOKEN = "token-de-teste"

    def __init__(self, url: str):
        self.url = url

    def pedido(self, pedido_id: str) -> dict:
        resposta = httpx.get(
            f"{self.url}/pedidos/{pedido_id}",
            headers={"Authorization": f"Bearer {self.TOKEN}"},
            timeout=5,
        )
        return resposta.json()


@pytest.fixture
def api_mock(monkeypatch):
    """Sobe a API mock com uvicorn em uma thread e aponta o agente para ela."""
    for nome in ("MOCK_TAXA_5XX", "MOCK_TAXA_429", "MOCK_TAXA_TIMEOUT", "POLITICAS_BACKEND"):
        monkeypatch.delenv(nome, raising=False)

    servidor = uvicorn.Server(
        uvicorn.Config(
            criar_app(token=ApiMockNoAr.TOKEN),
            host="127.0.0.1",
            port=0,
            log_config=None,
            access_log=False,
        )
    )
    thread = threading.Thread(target=servidor.run, daemon=True)
    thread.start()
    limite = time.monotonic() + 10
    while not servidor.started:
        if time.monotonic() > limite:
            raise RuntimeError("a API mock não subiu em 10 segundos")
        time.sleep(0.01)
    porta = servidor.servers[0].sockets[0].getsockname()[1]

    api = ApiMockNoAr(f"http://127.0.0.1:{porta}")
    monkeypatch.setenv("API_BASE_URL", api.url)
    monkeypatch.setenv("API_TOKEN", api.TOKEN)
    monkeypatch.setenv("API_MAX_TENTATIVAS", "2")
    try:
        yield api
    finally:
        servidor.should_exit = True
        thread.join(timeout=5)
