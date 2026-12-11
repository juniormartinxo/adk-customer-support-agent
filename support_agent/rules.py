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
MIN_DELAY_DAYS = 5
# A avaria precisa ser informada em até 7 dias depois da entrega.
DAMAGE_WINDOW_DAYS = 7
# Depois de 30 dias da entrega não se abre mais reembolso.
REQUEST_WINDOW_DAYS = 30
# O valor declarado é devolvido até este teto.
DECLARED_VALUE_CAP = Decimal("5000.00")

_CENT = Decimal("0.01")


class Status(StrEnum):
    IN_TRANSIT = "in_transit"
    DELIVERED = "delivered"
    LOST = "lost"
    CANCELED = "canceled"


class Rule(StrEnum):
    LOSS = "loss"
    DAMAGE = "damage"
    DELAY = "delay"
    ALREADY_REFUNDED = "already_refunded"
    WINDOW_CLOSED = "window_closed"
    NO_ISSUE = "no_issue"
    STATUS_NOT_REFUNDABLE = "status_not_refundable"


# Como o status aparece na explicação dada ao cliente.
_STATUS_LABELS = {
    Status.IN_TRANSIT: "em trânsito",
    Status.DELIVERED: "entregue",
    Status.LOST: "extraviado",
    Status.CANCELED: "cancelado",
}


class InvalidOrder(ValueError):
    """O pedido veio da API com campo ausente, malformado ou incoerente."""


@dataclass(frozen=True)
class Order:
    """Só os campos que a regra usa. Dados pessoais do destinatário ficam de fora."""

    order_id: str
    status: Status
    delivery_deadline: date
    delivery_date: date | None
    damage_reported_on: date | None
    shipping_cost: Decimal
    declared_value: Decimal
    refund_id: str | None

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> Order:
        try:
            order = cls(
                order_id=str(data["order_id"]),
                status=Status(data["status"]),
                delivery_deadline=date.fromisoformat(data["delivery_deadline"]),
                delivery_date=_optional_date(data.get("delivery_date")),
                damage_reported_on=_optional_date(data.get("damage_reported_on")),
                shipping_cost=_money(data["shipping_cost"]),
                declared_value=_money(data["declared_value"]),
                refund_id=data.get("refund_id") or None,
            )
        except (KeyError, TypeError, ValueError, InvalidOperation) as error:
            raise InvalidOrder(f"malformed order: {error!r}") from error

        if order.status is Status.DELIVERED and order.delivery_date is None:
            raise InvalidOrder("delivered order without a delivery date")
        if order.shipping_cost < 0 or order.declared_value < 0:
            raise InvalidOrder("negative value")
        return order


@dataclass(frozen=True)
class Eligibility:
    eligible: bool
    rule: Rule
    amount: Decimal
    explanation: str


def evaluate_refund(order: Order, today: date) -> Eligibility:
    """Decide se o pedido tem direito a reembolso e de quanto."""
    if order.refund_id:
        return _deny(
            Rule.ALREADY_REFUNDED,
            f"O pedido já tem o reembolso {order.refund_id}.",
        )

    if order.status is Status.LOST:
        declared = min(order.declared_value, DECLARED_VALUE_CAP)
        return _grant(
            Rule.LOSS,
            order.shipping_cost + declared,
            "Pedido extraviado: devolve o frete e o valor declarado, "
            f"este limitado a {format_brl(DECLARED_VALUE_CAP)}.",
        )

    if order.status is Status.DELIVERED:
        return _evaluate_delivered(order, today)

    if order.status is Status.IN_TRANSIT:
        delay = (today - order.delivery_deadline).days
        if delay > MIN_DELAY_DAYS:
            return _grant(
                Rule.DELAY,
                order.shipping_cost,
                f"Pedido em trânsito com {delay} dias de atraso "
                f"(mínimo: mais de {MIN_DELAY_DAYS}): devolve o frete.",
            )
        return _deny(
            Rule.NO_ISSUE,
            f"Pedido em trânsito, dentro do prazo ou com atraso de até {MIN_DELAY_DAYS} dias.",
        )

    return _deny(
        Rule.STATUS_NOT_REFUNDABLE,
        f"Pedido com status '{_STATUS_LABELS[order.status]}' não tem reembolso por esta regra.",
    )


def _evaluate_delivered(order: Order, today: date) -> Eligibility:
    delivery = order.delivery_date
    if delivery is None or delivery > today:
        raise InvalidOrder("delivery date missing or in the future")

    days_since_delivery = (today - delivery).days
    if days_since_delivery > REQUEST_WINDOW_DAYS:
        return _deny(
            Rule.WINDOW_CLOSED,
            f"Entrega há {days_since_delivery} dias: o prazo de "
            f"{REQUEST_WINDOW_DAYS} dias para pedir reembolso acabou.",
        )

    if order.damage_reported_on is not None:
        days_until_report = (order.damage_reported_on - delivery).days
        if 0 <= days_until_report <= DAMAGE_WINDOW_DAYS:
            return _grant(
                Rule.DAMAGE,
                min(order.declared_value, DECLARED_VALUE_CAP),
                f"Avaria informada {days_until_report} dias após a entrega "
                f"(limite: {DAMAGE_WINDOW_DAYS}): devolve o valor declarado, "
                f"limitado a {format_brl(DECLARED_VALUE_CAP)}.",
            )

    delay = (delivery - order.delivery_deadline).days
    if delay > MIN_DELAY_DAYS:
        return _grant(
            Rule.DELAY,
            order.shipping_cost,
            f"Entrega com {delay} dias de atraso "
            f"(mínimo: mais de {MIN_DELAY_DAYS}): devolve o frete.",
        )

    return _deny(
        Rule.NO_ISSUE,
        "Pedido entregue sem atraso acima de "
        f"{MIN_DELAY_DAYS} dias e sem avaria informada em até "
        f"{DAMAGE_WINDOW_DAYS} dias.",
    )


def format_brl(amount: Decimal) -> str:
    """89.9 -> 'R$ 89,90'; 5120 -> 'R$ 5.120,00'. O modelo repete, não formata."""
    whole, cents = f"{amount.quantize(_CENT):,.2f}".split(".")
    return f"R$ {whole.replace(',', '.')},{cents}"


def _grant(rule: Rule, amount: Decimal, explanation: str) -> Eligibility:
    return Eligibility(True, rule, amount.quantize(_CENT), explanation)


def _deny(rule: Rule, explanation: str) -> Eligibility:
    return Eligibility(False, rule, Decimal("0.00"), explanation)


def _optional_date(amount: str | None) -> date | None:
    return date.fromisoformat(amount) if amount else None


def _money(amount: Any) -> Decimal:
    # float é recusado de propósito: dinheiro trafega como texto ("89.90").
    if isinstance(amount, float):
        raise TypeError("monetary value as float; the API must send text")
    return Decimal(str(amount))
