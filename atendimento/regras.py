"""Regra de reembolso da LogiBR.

Python puro: sem rede, sem relógio e sem LLM. A data de hoje entra por parâmetro,
então o mesmo pedido na mesma data dá sempre o mesmo resultado. O modelo nunca
decide elegibilidade nem valor: ele só repassa o que sai daqui.

Vale uma regra por pedido, nesta ordem de precedência: extravio, avaria, atraso.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any

# Atraso só gera reembolso quando passa de 5 dias (6 em diante).
ATRASO_MINIMO_DIAS = 5
# A avaria precisa ser informada em até 7 dias depois da entrega.
JANELA_AVARIA_DIAS = 7
# Depois de 30 dias da entrega não se abre mais reembolso.
JANELA_SOLICITACAO_DIAS = 30
# O valor declarado é devolvido até este teto.
TETO_VALOR_DECLARADO = Decimal("5000.00")

_CENTAVO = Decimal("0.01")


class Status(StrEnum):
    EM_TRANSITO = "em_transito"
    ENTREGUE = "entregue"
    EXTRAVIADO = "extraviado"
    CANCELADO = "cancelado"


class Regra(StrEnum):
    EXTRAVIO = "extravio"
    AVARIA = "avaria"
    ATRASO = "atraso"
    JA_REEMBOLSADO = "ja_reembolsado"
    PRAZO_ENCERRADO = "prazo_encerrado"
    SEM_OCORRENCIA = "sem_ocorrencia"
    STATUS_SEM_REEMBOLSO = "status_sem_reembolso"


class PedidoInvalido(ValueError):
    """O pedido veio da API com campo ausente, malformado ou incoerente."""


@dataclass(frozen=True)
class Pedido:
    """Só os campos que a regra usa. Dados pessoais do destinatário ficam de fora."""

    pedido_id: str
    status: Status
    prazo_entrega: date
    data_entrega: date | None
    avaria_informada_em: date | None
    valor_frete: Decimal
    valor_declarado: Decimal
    reembolso_id: str | None

    @classmethod
    def de_api(cls, dados: dict[str, Any]) -> Pedido:
        try:
            pedido = cls(
                pedido_id=str(dados["pedido_id"]),
                status=Status(dados["status"]),
                prazo_entrega=date.fromisoformat(dados["prazo_entrega"]),
                data_entrega=_data_opcional(dados.get("data_entrega")),
                avaria_informada_em=_data_opcional(dados.get("avaria_informada_em")),
                valor_frete=_dinheiro(dados["valor_frete"]),
                valor_declarado=_dinheiro(dados["valor_declarado"]),
                reembolso_id=dados.get("reembolso_id") or None,
            )
        except (KeyError, TypeError, ValueError, InvalidOperation) as erro:
            raise PedidoInvalido(f"pedido malformado: {erro!r}") from erro

        if pedido.status is Status.ENTREGUE and pedido.data_entrega is None:
            raise PedidoInvalido("pedido entregue sem data de entrega")
        if pedido.valor_frete < 0 or pedido.valor_declarado < 0:
            raise PedidoInvalido("valor negativo")
        return pedido


@dataclass(frozen=True)
class Elegibilidade:
    elegivel: bool
    regra: Regra
    valor: Decimal
    explicacao: str


def avaliar_reembolso(pedido: Pedido, hoje: date) -> Elegibilidade:
    """Decide se o pedido tem direito a reembolso e de quanto."""
    if pedido.reembolso_id:
        return _negar(
            Regra.JA_REEMBOLSADO,
            f"O pedido já tem o reembolso {pedido.reembolso_id}.",
        )

    if pedido.status is Status.EXTRAVIADO:
        declarado = min(pedido.valor_declarado, TETO_VALOR_DECLARADO)
        return _conceder(
            Regra.EXTRAVIO,
            pedido.valor_frete + declarado,
            "Pedido extraviado: devolve o frete e o valor declarado, "
            f"este limitado a {formatar_reais(TETO_VALOR_DECLARADO)}.",
        )

    if pedido.status is Status.ENTREGUE:
        return _avaliar_entregue(pedido, hoje)

    if pedido.status is Status.EM_TRANSITO:
        atraso = (hoje - pedido.prazo_entrega).days
        if atraso > ATRASO_MINIMO_DIAS:
            return _conceder(
                Regra.ATRASO,
                pedido.valor_frete,
                f"Pedido em trânsito com {atraso} dias de atraso "
                f"(mínimo: mais de {ATRASO_MINIMO_DIAS}): devolve o frete.",
            )
        return _negar(
            Regra.SEM_OCORRENCIA,
            f"Pedido em trânsito, dentro do prazo ou com atraso de até {ATRASO_MINIMO_DIAS} dias.",
        )

    return _negar(
        Regra.STATUS_SEM_REEMBOLSO,
        f"Pedido com status '{pedido.status.value}' não tem reembolso por esta regra.",
    )


def _avaliar_entregue(pedido: Pedido, hoje: date) -> Elegibilidade:
    entrega = pedido.data_entrega
    if entrega is None or entrega > hoje:
        raise PedidoInvalido("data de entrega ausente ou no futuro")

    dias_desde_entrega = (hoje - entrega).days
    if dias_desde_entrega > JANELA_SOLICITACAO_DIAS:
        return _negar(
            Regra.PRAZO_ENCERRADO,
            f"Entrega há {dias_desde_entrega} dias: o prazo de "
            f"{JANELA_SOLICITACAO_DIAS} dias para pedir reembolso acabou.",
        )

    if pedido.avaria_informada_em is not None:
        dias_ate_aviso = (pedido.avaria_informada_em - entrega).days
        if 0 <= dias_ate_aviso <= JANELA_AVARIA_DIAS:
            return _conceder(
                Regra.AVARIA,
                min(pedido.valor_declarado, TETO_VALOR_DECLARADO),
                f"Avaria informada {dias_ate_aviso} dias após a entrega "
                f"(limite: {JANELA_AVARIA_DIAS}): devolve o valor declarado, "
                f"limitado a {formatar_reais(TETO_VALOR_DECLARADO)}.",
            )

    atraso = (entrega - pedido.prazo_entrega).days
    if atraso > ATRASO_MINIMO_DIAS:
        return _conceder(
            Regra.ATRASO,
            pedido.valor_frete,
            f"Entrega com {atraso} dias de atraso "
            f"(mínimo: mais de {ATRASO_MINIMO_DIAS}): devolve o frete.",
        )

    return _negar(
        Regra.SEM_OCORRENCIA,
        "Pedido entregue sem atraso acima de "
        f"{ATRASO_MINIMO_DIAS} dias e sem avaria informada em até "
        f"{JANELA_AVARIA_DIAS} dias.",
    )


def formatar_reais(valor: Decimal) -> str:
    """89.9 -> 'R$ 89,90'; 5120 -> 'R$ 5.120,00'. O modelo repete, não formata."""
    inteiro, centavos = f"{valor.quantize(_CENTAVO):,.2f}".split(".")
    return f"R$ {inteiro.replace(',', '.')},{centavos}"


def _conceder(regra: Regra, valor: Decimal, explicacao: str) -> Elegibilidade:
    return Elegibilidade(True, regra, valor.quantize(_CENTAVO), explicacao)


def _negar(regra: Regra, explicacao: str) -> Elegibilidade:
    return Elegibilidade(False, regra, Decimal("0.00"), explicacao)


def _data_opcional(valor: str | None) -> date | None:
    return date.fromisoformat(valor) if valor else None


def _dinheiro(valor: Any) -> Decimal:
    # float é recusado de propósito: dinheiro trafega como texto ("89.90").
    if isinstance(valor, float):
        raise TypeError("valor monetário em float; a API deve mandar texto")
    return Decimal(str(valor))
