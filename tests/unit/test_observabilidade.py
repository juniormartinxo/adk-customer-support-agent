import logging
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

from api_mock.main import criar_app
from atendimento.cliente_api import ClienteApi, ErroIndisponivel, ErroNaoEncontrado
from atendimento.observabilidade import (
    _ganchos,
    configurar_telemetria,
    conversa,
    correlation_id_atual,
    tracer,
)

logger = logging.getLogger("teste.observabilidade")


# --- logs JSON e correlation id ---------------------------------------------


def test_log_sai_em_json_com_os_campos_fixos(logs_json):
    logger.info("pedido consultado", extra={"pedido_id": "LBR-1001", "tentativas": 2})

    (registro,) = logs_json()
    assert registro["severity"] == "INFO"
    assert registro["logger"] == "teste.observabilidade"
    assert registro["message"] == "pedido consultado"
    assert registro["pedido_id"] == "LBR-1001"
    assert registro["tentativas"] == 2
    assert registro["correlation_id"] is None
    assert registro["timestamp"].endswith("+00:00")


def test_log_dentro_da_conversa_leva_o_correlation_id(logs_json):
    with conversa("sessao-abc"):
        logger.info("dentro")
    logger.info("fora")

    dentro, fora = logs_json()
    assert dentro["correlation_id"] == "sessao-abc"
    assert fora["correlation_id"] is None
    assert correlation_id_atual() is None


def test_log_mascara_dados_pessoais_na_mensagem_nos_extras_e_na_excecao(logs_json):
    try:
        raise RuntimeError("falha ao avisar ana@exemplo.com")
    except RuntimeError:
        logger.exception(
            "cliente com CPF %s",
            "123.456.789-09",
            extra={"destinatario": {"telefone": "(11) 91234-5678"}},
        )

    (registro,) = logs_json()
    texto = str(registro)
    assert "123.456.789-09" not in texto
    assert "ana@exemplo.com" not in texto
    assert "91234-5678" not in texto
    assert registro["message"] == "cliente com CPF ***.***.***-09"
    assert registro["destinatario"] == {"telefone": "(**) *****-5678"}
    assert "a***@exemplo.com" in registro["exception"]


def test_log_dentro_de_um_span_leva_o_trace_id_sem_mascarar(logs_json):
    with tracer.start_as_current_span("teste") as span:
        logger.info("com trace")

    (registro,) = logs_json()
    assert registro["trace_id"] == format(span.get_span_context().trace_id, "032x")
    assert registro["span_id"] == format(span.get_span_context().span_id, "016x")


# --- cliente HTTP: cabeçalho, métricas e span -------------------------------


def cliente_com_roteiro(*respostas):
    fila = list(respostas)
    requisicoes = []

    def responder(request: httpx.Request) -> httpx.Response:
        requisicoes.append(request)
        passo = fila.pop(0)
        if isinstance(passo, Exception):
            raise passo
        return passo

    async def dormir(_: float) -> None:
        return None

    api = ClienteApi(
        "http://api.teste",
        "token-de-teste",
        timeout_s=1,
        max_tentativas=3,
        transport=httpx.MockTransport(responder),
        dormir=dormir,
    )
    return api, requisicoes


async def test_cliente_envia_o_correlation_id_da_conversa():
    api, requisicoes = cliente_com_roteiro(
        httpx.Response(200, json={}), httpx.Response(200, json={})
    )

    with conversa("sessao-abc"):
        await api.consultar_pedido("LBR-1001")
    await api.consultar_pedido("LBR-1001")

    assert requisicoes[0].headers["X-Correlation-ID"] == "sessao-abc"
    assert "X-Correlation-ID" not in requisicoes[1].headers


async def test_retries_viram_metrica_por_motivo(metricas):
    antes_503 = metricas.total("atendimento.api.retries", motivo="http_503")
    antes_timeout = metricas.total("atendimento.api.retries", motivo="timeout")
    api, _ = cliente_com_roteiro(
        httpx.Response(503), httpx.ReadTimeout("lento"), httpx.Response(200, json={})
    )

    await api.consultar_pedido("LBR-1001")

    assert metricas.total("atendimento.api.retries", motivo="http_503") == antes_503 + 1
    assert metricas.total("atendimento.api.retries", motivo="timeout") == antes_timeout + 1


async def test_erros_viram_metrica_por_codigo(metricas):
    antes_404 = metricas.total("atendimento.api.erros", codigo="nao_encontrado")
    antes_indisponivel = metricas.total("atendimento.api.erros", codigo="indisponivel")
    api, _ = cliente_com_roteiro(httpx.Response(404), *[httpx.Response(503)] * 3)

    with pytest.raises(ErroNaoEncontrado):
        await api.consultar_pedido("LBR-9999")
    with pytest.raises(ErroIndisponivel):
        await api.consultar_pedido("LBR-1001")

    assert metricas.total("atendimento.api.erros", codigo="nao_encontrado") == antes_404 + 1
    assert metricas.total("atendimento.api.erros", codigo="indisponivel") == antes_indisponivel + 1


async def test_duracao_e_registrada_por_operacao_e_resultado(metricas):
    filtro = {"operacao": "consultar_pedido", "resultado": "ok"}
    antes = metricas.total("atendimento.api.duracao", **filtro)
    api, _ = cliente_com_roteiro(httpx.Response(200, json={}))

    await api.consultar_pedido("LBR-1001")

    assert metricas.total("atendimento.api.duracao", **filtro) == antes + 1


async def test_span_da_chamada_tem_rota_sem_id_tentativas_e_eventos_de_retry(spans):
    api, _ = cliente_com_roteiro(httpx.Response(503), httpx.Response(200, json={}))

    await api.consultar_pedido("LBR-1001")

    (span,) = spans()
    assert span.name == "GET /pedidos/{pedido_id}"
    assert span.attributes["atendimento.tentativas"] == 2
    assert [evento.name for evento in span.events] == ["retry"]


async def test_span_de_erro_nao_guarda_a_mensagem_da_api(spans):
    api, _ = cliente_com_roteiro(httpx.Response(404, json={"detail": "ana@exemplo.com"}))

    with pytest.raises(ErroNaoEncontrado):
        await api.consultar_pedido("LBR-9999")

    (span,) = spans()
    assert span.status.description == "nao_encontrado"
    assert span.events == ()


# --- API mock ---------------------------------------------------------------


def test_api_mock_loga_a_requisicao_com_o_correlation_id_recebido(logs_json):
    api = TestClient(criar_app(token="t", hoje=lambda: date(2026, 12, 11)))

    api.get(
        "/pedidos/LBR-1001",
        headers={"Authorization": "Bearer t", "X-Correlation-ID": "sessao-abc"},
    )

    registro = next(r for r in logs_json() if r["message"] == "requisição atendida")
    assert registro["correlation_id"] == "sessao-abc"
    assert (registro["metodo"], registro["caminho"], registro["status"]) == (
        "GET",
        "/pedidos/LBR-1001",
        200,
    )


# --- configuração da telemetria ---------------------------------------------


def test_destino_desconhecido_e_recusado():
    with pytest.raises(ValueError, match="OTEL_DESTINO"):
        configurar_telemetria("datadog")


def test_destino_nenhum_nao_faz_nada():
    configurar_telemetria("nenhum")


def test_destino_console_monta_exportadores_de_trace_e_de_metrica():
    (ganchos,) = _ganchos("console")

    assert len(ganchos.span_processors) == 1
    assert len(ganchos.metric_readers) == 1


def test_destino_otlp_sem_endpoint_e_recusado(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", raising=False)

    with pytest.raises(ValueError, match="OTEL_EXPORTER_OTLP_ENDPOINT"):
        configurar_telemetria("otlp")


def test_em_gcp_o_log_leva_os_campos_que_ligam_a_linha_ao_trace(logs_json, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "meu-projeto")
    with tracer.start_as_current_span("operacao") as span:
        logging.getLogger("teste").info("dentro do span")

    (registro,) = logs_json()
    trace_id = format(span.get_span_context().trace_id, "032x")
    assert registro["logging.googleapis.com/trace"] == f"projects/meu-projeto/traces/{trace_id}"
    assert registro["logging.googleapis.com/spanId"] == registro["span_id"]
    assert registro["logging.googleapis.com/trace_sampled"] is True


def test_fora_de_gcp_o_log_nao_leva_campos_do_cloud_logging(logs_json, monkeypatch):
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    with tracer.start_as_current_span("operacao"):
        logging.getLogger("teste").info("dentro do span")

    (registro,) = logs_json()
    assert not [chave for chave in registro if chave.startswith("logging.googleapis.com/")]
