"""Cliente HTTP com falhas simuladas.

A rede é um httpx.MockTransport que segue um roteiro; o relógio e o sorteio do
jitter são injetados. Nenhum teste dorme de verdade.
"""

from datetime import date
from decimal import Decimal

import httpx
import pytest

from api_mock.main import criar_app
from atendimento.cliente_api import (
    ClienteApi,
    ErroAutenticacao,
    ErroConflito,
    ErroIndisponivel,
    ErroNaoEncontrado,
    ErroRequisicaoInvalida,
    ErroRespostaInvalida,
)

PEDIDO = {"pedido_id": "LBR-1001", "status": "entregue"}


class Roteiro:
    """Responde cada requisição com o próximo item: Response ou exceção."""

    def __init__(self, *passos):
        self.passos = list(passos)
        self.requisicoes: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requisicoes.append(request)
        passo = self.passos.pop(0)
        if isinstance(passo, Exception):
            raise passo
        return passo


def cliente(roteiro, *, max_tentativas=3, aleatorio=lambda: 1.0, **opcoes):
    esperas: list[float] = []

    async def dormir(segundos: float) -> None:
        esperas.append(segundos)

    api = ClienteApi(
        "http://api.teste",
        "token-de-teste",
        timeout_s=2.5,
        max_tentativas=max_tentativas,
        transport=httpx.MockTransport(roteiro),
        dormir=dormir,
        aleatorio=aleatorio,
        **opcoes,
    )
    return api, esperas


def ok(corpo=PEDIDO, status=200):
    return httpx.Response(status, json=corpo)


# --- caminho feliz ----------------------------------------------------------


async def test_envia_bearer_token_e_devolve_o_json():
    roteiro = Roteiro(ok())
    api, esperas = cliente(roteiro)

    assert await api.consultar_pedido("LBR-1001") == PEDIDO

    requisicao = roteiro.requisicoes[0]
    assert requisicao.headers["Authorization"] == "Bearer token-de-teste"
    assert requisicao.url.path == "/pedidos/LBR-1001"
    assert esperas == []


async def test_toda_requisicao_sai_com_timeout_explicito():
    roteiro = Roteiro(ok())
    api, _ = cliente(roteiro)

    await api.consultar_pedido("LBR-1001")

    assert roteiro.requisicoes[0].extensions["timeout"] == {
        "connect": 2.5,
        "read": 2.5,
        "write": 2.5,
        "pool": 2.5,
    }


async def test_id_do_pedido_nao_vira_outro_caminho():
    roteiro = Roteiro(ok())
    api, _ = cliente(roteiro)

    await api.consultar_pedido("../admin")

    assert roteiro.requisicoes[0].url.raw_path == b"/pedidos/..%2Fadmin"


# --- nova tentativa só para falha transitória -------------------------------


@pytest.mark.parametrize("status", [500, 502, 503, 504])
async def test_5xx_e_tentado_de_novo_ate_dar_certo(status):
    roteiro = Roteiro(httpx.Response(status), httpx.Response(status), ok())
    api, esperas = cliente(roteiro)

    assert await api.consultar_pedido("LBR-1001") == PEDIDO
    assert len(roteiro.requisicoes) == 3
    # Com o sorteio fixo em 1.0, as esperas são o máximo de cada degrau: base e 2x base.
    assert esperas == [0.2, 0.4]


async def test_timeout_e_erro_de_rede_sao_tentados_de_novo():
    roteiro = Roteiro(httpx.ReadTimeout("lento"), httpx.ConnectError("recusou"), ok())
    api, esperas = cliente(roteiro)

    assert await api.consultar_pedido("LBR-1001") == PEDIDO
    assert len(esperas) == 2


async def test_429_respeita_o_retry_after():
    roteiro = Roteiro(httpx.Response(429, headers={"Retry-After": "2"}), ok())
    api, esperas = cliente(roteiro)

    await api.consultar_pedido("LBR-1001")

    assert esperas == [2.0]


async def test_retry_after_absurdo_e_limitado_ao_teto():
    roteiro = Roteiro(httpx.Response(429, headers={"Retry-After": "3600"}), ok())
    api, esperas = cliente(roteiro)

    await api.consultar_pedido("LBR-1001")

    assert esperas == [5.0]


async def test_jitter_sorteia_entre_zero_e_o_maximo_do_degrau():
    roteiro = Roteiro(httpx.Response(503), httpx.Response(503), ok())
    api, esperas = cliente(roteiro, aleatorio=lambda: 0.5)

    await api.consultar_pedido("LBR-1001")

    assert esperas == [0.1, 0.2]


async def test_backoff_exponencial_nao_passa_do_teto():
    roteiro = Roteiro(*[httpx.Response(503)] * 7, ok())
    api, esperas = cliente(roteiro, max_tentativas=8, teto_backoff_s=1.0)

    await api.consultar_pedido("LBR-1001")

    assert esperas == [0.2, 0.4, 0.8, 1.0, 1.0, 1.0, 1.0]


async def test_desiste_no_limite_de_tentativas_com_erro_tipado():
    roteiro = Roteiro(httpx.Response(503), httpx.ReadTimeout("lento"), httpx.Response(503))
    api, esperas = cliente(roteiro, max_tentativas=3)

    with pytest.raises(ErroIndisponivel) as info:
        await api.consultar_pedido("LBR-1001")

    assert len(roteiro.requisicoes) == 3
    assert len(esperas) == 2  # não dorme depois da última tentativa
    assert info.value.tentativas == 3
    assert info.value.codigo == "indisponivel"
    assert info.value.transitorio is True


@pytest.mark.parametrize(
    ("status", "erro"),
    [
        (401, ErroAutenticacao),
        (403, ErroAutenticacao),
        (404, ErroNaoEncontrado),
        (409, ErroConflito),
        (400, ErroRequisicaoInvalida),
        (422, ErroRequisicaoInvalida),
    ],
)
async def test_erro_do_cliente_nao_e_tentado_de_novo(status, erro):
    roteiro = Roteiro(httpx.Response(status, json={"detail": "motivo dado pela API"}))
    api, esperas = cliente(roteiro)

    with pytest.raises(erro) as info:
        await api.consultar_pedido("LBR-1001")

    assert len(roteiro.requisicoes) == 1
    assert esperas == []
    assert info.value.status_http == status
    assert "motivo dado pela API" in info.value.mensagem
    assert info.value.transitorio is False


async def test_resposta_que_nao_e_json_vira_erro_tipado():
    roteiro = Roteiro(httpx.Response(200, text="<html>manutenção</html>"))
    api, _ = cliente(roteiro)

    with pytest.raises(ErroRespostaInvalida):
        await api.consultar_pedido("LBR-1001")


async def test_detalhe_longo_da_api_e_truncado():
    roteiro = Roteiro(httpx.Response(400, json={"detail": "x" * 5000}))
    api, _ = cliente(roteiro)

    with pytest.raises(ErroRequisicaoInvalida) as info:
        await api.consultar_pedido("LBR-1001")

    assert len(info.value.mensagem) < 300


# --- reembolso e idempotência -----------------------------------------------


async def test_reembolso_repete_a_mesma_chave_em_todas_as_tentativas():
    roteiro = Roteiro(httpx.Response(503), httpx.ReadTimeout("lento"), ok({"reembolso_id": "R1"}))
    api, _ = cliente(roteiro)

    await api.abrir_reembolso("LBR-1001", "atraso", Decimal("89.90"), "chave-1")

    assert [r.headers["Idempotency-Key"] for r in roteiro.requisicoes] == ["chave-1"] * 3
    assert roteiro.requisicoes[0].content == (
        b'{"pedido_id":"LBR-1001","motivo":"atraso","valor":"89.90"}'
    )


async def test_reembolso_sem_chave_nem_sai_do_cliente():
    roteiro = Roteiro()
    api, _ = cliente(roteiro)

    with pytest.raises(ValueError, match="idempotência"):
        await api.abrir_reembolso("LBR-1001", "atraso", Decimal("89.90"), "")

    assert roteiro.requisicoes == []


class RespostaPerdidaNaPrimeiraVez(httpx.AsyncBaseTransport):
    """Entrega a requisição à API mock, mas "perde" a primeira resposta.

    É o caso que a chave de idempotência resolve: o servidor gravou, o cliente
    não ficou sabendo e tenta de novo.
    """

    def __init__(self, app):
        self._api = httpx.ASGITransport(app=app)
        self.entregues = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        resposta = await self._api.handle_async_request(request)
        self.entregues += 1
        if self.entregues == 1:
            await resposta.aclose()
            raise httpx.ReadTimeout("resposta perdida", request=request)
        return resposta


async def test_resposta_perdida_depois_de_gravar_nao_duplica_o_reembolso():
    app = criar_app(token="token-de-teste", hoje=lambda: date(2026, 12, 11))
    transporte = RespostaPerdidaNaPrimeiraVez(app)

    async def dormir(_: float) -> None:
        return None

    api = ClienteApi(
        "http://api.teste",
        "token-de-teste",
        timeout_s=2,
        max_tentativas=3,
        transport=transporte,
        dormir=dormir,
    )

    reembolso = await api.abrir_reembolso("LBR-1001", "atraso", Decimal("89.90"), "chave-1")

    assert transporte.entregues == 2  # a API recebeu o POST duas vezes
    pedido = await api.consultar_pedido("LBR-1001")
    assert pedido["reembolso_id"] == reembolso["reembolso_id"] == "RMB-0002"
