from datetime import date, timedelta
from decimal import Decimal

import pytest

from atendimento.regras import (
    TETO_VALOR_DECLARADO,
    Pedido,
    PedidoInvalido,
    Regra,
    Status,
    avaliar_reembolso,
    formatar_reais,
)

HOJE = date(2026, 12, 11)


def dias_atras(n: int) -> date:
    return HOJE - timedelta(days=n)


def pedido(**mudancas) -> Pedido:
    base = {
        "pedido_id": "LBR-1",
        "status": Status.ENTREGUE,
        "prazo_entrega": dias_atras(10),
        "data_entrega": dias_atras(10),
        "avaria_informada_em": None,
        "valor_frete": Decimal("89.90"),
        "valor_declarado": Decimal("1200.00"),
        "reembolso_id": None,
    }
    return Pedido(**(base | mudancas))


# --- atraso -----------------------------------------------------------------


def test_entregue_no_prazo_nao_tem_reembolso():
    resultado = avaliar_reembolso(pedido(), HOJE)

    assert resultado.elegivel is False
    assert resultado.regra is Regra.SEM_OCORRENCIA
    assert resultado.valor == Decimal("0.00")


def test_atraso_de_exatamente_5_dias_nao_basta():
    p = pedido(prazo_entrega=dias_atras(15), data_entrega=dias_atras(10))

    assert avaliar_reembolso(p, HOJE).elegivel is False


def test_atraso_de_6_dias_devolve_o_frete():
    p = pedido(prazo_entrega=dias_atras(16), data_entrega=dias_atras(10))

    resultado = avaliar_reembolso(p, HOJE)

    assert resultado.elegivel is True
    assert resultado.regra is Regra.ATRASO
    assert resultado.valor == Decimal("89.90")


def test_em_transito_atrasado_mais_de_5_dias_devolve_o_frete():
    p = pedido(status=Status.EM_TRANSITO, prazo_entrega=dias_atras(6), data_entrega=None)

    resultado = avaliar_reembolso(p, HOJE)

    assert (resultado.elegivel, resultado.regra) == (True, Regra.ATRASO)
    assert resultado.valor == Decimal("89.90")


def test_em_transito_dentro_do_prazo_nao_tem_reembolso():
    p = pedido(status=Status.EM_TRANSITO, prazo_entrega=HOJE + timedelta(days=2), data_entrega=None)

    assert avaliar_reembolso(p, HOJE).regra is Regra.SEM_OCORRENCIA


# --- avaria -----------------------------------------------------------------


def test_avaria_informada_no_setimo_dia_devolve_o_valor_declarado():
    p = pedido(data_entrega=dias_atras(10), avaria_informada_em=dias_atras(3))

    resultado = avaliar_reembolso(p, HOJE)

    assert (resultado.elegivel, resultado.regra) == (True, Regra.AVARIA)
    assert resultado.valor == Decimal("1200.00")


def test_avaria_informada_no_oitavo_dia_nao_vale():
    p = pedido(data_entrega=dias_atras(10), avaria_informada_em=dias_atras(2))

    assert avaliar_reembolso(p, HOJE).elegivel is False


def test_avaria_tem_precedencia_sobre_atraso():
    p = pedido(
        prazo_entrega=dias_atras(20),
        data_entrega=dias_atras(10),
        avaria_informada_em=dias_atras(9),
    )

    assert avaliar_reembolso(p, HOJE).regra is Regra.AVARIA


def test_avaria_fora_da_janela_ainda_pode_ter_reembolso_por_atraso():
    p = pedido(
        prazo_entrega=dias_atras(20),
        data_entrega=dias_atras(10),
        avaria_informada_em=dias_atras(1),
    )

    resultado = avaliar_reembolso(p, HOJE)

    assert (resultado.regra, resultado.valor) == (Regra.ATRASO, Decimal("89.90"))


# --- extravio e teto --------------------------------------------------------


def test_extravio_devolve_frete_mais_valor_declarado():
    p = pedido(status=Status.EXTRAVIADO, data_entrega=None)

    resultado = avaliar_reembolso(p, HOJE)

    assert (resultado.elegivel, resultado.regra) == (True, Regra.EXTRAVIO)
    assert resultado.valor == Decimal("1289.90")


def test_valor_declarado_acima_do_teto_e_limitado():
    p = pedido(status=Status.EXTRAVIADO, data_entrega=None, valor_declarado=Decimal("9000.00"))

    resultado = avaliar_reembolso(p, HOJE)

    assert resultado.valor == TETO_VALOR_DECLARADO + Decimal("89.90")


# --- negativas --------------------------------------------------------------


def test_pedido_ja_reembolsado_nao_tem_segundo_reembolso():
    p = pedido(status=Status.EXTRAVIADO, data_entrega=None, reembolso_id="RMB-7")

    resultado = avaliar_reembolso(p, HOJE)

    assert (resultado.elegivel, resultado.regra) == (False, Regra.JA_REEMBOLSADO)
    assert "RMB-7" in resultado.explicacao


def test_no_trigesimo_dia_ainda_pode_pedir():
    p = pedido(prazo_entrega=dias_atras(40), data_entrega=dias_atras(30))

    assert avaliar_reembolso(p, HOJE).elegivel is True


def test_no_dia_31_o_prazo_acabou_mesmo_com_atraso():
    p = pedido(prazo_entrega=dias_atras(41), data_entrega=dias_atras(31))

    resultado = avaliar_reembolso(p, HOJE)

    assert (resultado.elegivel, resultado.regra) == (False, Regra.PRAZO_ENCERRADO)


def test_pedido_cancelado_nao_tem_reembolso():
    p = pedido(status=Status.CANCELADO, data_entrega=None)

    assert avaliar_reembolso(p, HOJE).regra is Regra.STATUS_SEM_REEMBOLSO


def test_entrega_no_futuro_e_dado_invalido():
    p = pedido(data_entrega=HOJE + timedelta(days=1))

    with pytest.raises(PedidoInvalido):
        avaliar_reembolso(p, HOJE)


def test_mesma_entrada_mesma_saida():
    p = pedido(status=Status.EXTRAVIADO, data_entrega=None)

    assert avaliar_reembolso(p, HOJE) == avaliar_reembolso(p, HOJE)


# --- leitura do payload da API ----------------------------------------------

PAYLOAD = {
    "pedido_id": "LBR-1001",
    "status": "entregue",
    "prazo_entrega": "2026-11-20",
    "data_entrega": "2026-11-28",
    "avaria_informada_em": None,
    "valor_frete": "0.10",
    "valor_declarado": "0.20",
    "reembolso_id": None,
    "destinatario": {"nome": "Ana", "cpf": "123.456.789-09"},
}


def test_de_api_le_dinheiro_como_decimal_exato():
    p = Pedido.de_api(PAYLOAD)

    # Com float, 0.10 + 0.20 daria 0.30000000000000004.
    assert p.valor_frete + p.valor_declarado == Decimal("0.30")
    assert p.data_entrega == date(2026, 11, 28)


def test_de_api_nao_guarda_dados_pessoais():
    assert not hasattr(Pedido.de_api(PAYLOAD), "destinatario")


@pytest.mark.parametrize(
    "mudanca",
    [
        {"status": "teletransportado"},
        {"prazo_entrega": "20/11/2026"},
        {"valor_frete": "oitenta"},
        {"valor_frete": 89.9},
        {"valor_declarado": "-1.00"},
        {"data_entrega": None},
    ],
)
def test_de_api_recusa_payload_malformado(mudanca):
    with pytest.raises(PedidoInvalido):
        Pedido.de_api(PAYLOAD | mudanca)


def test_de_api_recusa_payload_sem_campo_obrigatorio():
    incompleto = {k: v for k, v in PAYLOAD.items() if k != "valor_frete"}

    with pytest.raises(PedidoInvalido):
        Pedido.de_api(incompleto)


@pytest.mark.parametrize(
    ("valor", "esperado"),
    [
        ("89.9", "R$ 89,90"),
        ("5120", "R$ 5.120,00"),
        ("0.5", "R$ 0,50"),
        ("1234567.891", "R$ 1.234.567,89"),
    ],
)
def test_formata_valor_em_reais(valor, esperado):
    assert formatar_reais(Decimal(valor)) == esperado
