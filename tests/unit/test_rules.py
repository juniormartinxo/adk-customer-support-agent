from datetime import date, timedelta
from decimal import Decimal

import pytest

from support_agent.rules import (
    DECLARED_VALUE_CAP,
    InvalidOrder,
    Order,
    Rule,
    Status,
    evaluate_refund,
    format_brl,
)

TODAY = date(2026, 12, 11)


def days_ago(n: int) -> date:
    return TODAY - timedelta(days=n)


def order(**changes) -> Order:
    base = {
        "order_id": "LBR-1",
        "status": Status.DELIVERED,
        "delivery_deadline": days_ago(10),
        "delivery_date": days_ago(10),
        "damage_reported_on": None,
        "shipping_cost": Decimal("89.90"),
        "declared_value": Decimal("1200.00"),
        "refund_id": None,
    }
    return Order(**(base | changes))


# --- atraso -----------------------------------------------------------------


def test_delivered_on_time_gets_no_refund():
    result = evaluate_refund(order(), TODAY)

    assert result.eligible is False
    assert result.rule is Rule.NO_ISSUE
    assert result.amount == Decimal("0.00")


def test_delay_of_exactly_5_days_is_not_enough():
    p = order(delivery_deadline=days_ago(15), delivery_date=days_ago(10))

    assert evaluate_refund(p, TODAY).eligible is False


def test_delay_of_6_days_refunds_shipping():
    p = order(delivery_deadline=days_ago(16), delivery_date=days_ago(10))

    result = evaluate_refund(p, TODAY)

    assert result.eligible is True
    assert result.rule is Rule.DELAY
    assert result.amount == Decimal("89.90")


def test_in_transit_delayed_over_5_days_refunds_shipping():
    p = order(status=Status.IN_TRANSIT, delivery_deadline=days_ago(6), delivery_date=None)

    result = evaluate_refund(p, TODAY)

    assert (result.eligible, result.rule) == (True, Rule.DELAY)
    assert result.amount == Decimal("89.90")


def test_in_transit_on_time_gets_no_refund():
    p = order(
        status=Status.IN_TRANSIT, delivery_deadline=TODAY + timedelta(days=2), delivery_date=None
    )

    assert evaluate_refund(p, TODAY).rule is Rule.NO_ISSUE


# --- avaria -----------------------------------------------------------------


def test_damage_reported_on_day_7_refunds_declared_value():
    p = order(delivery_date=days_ago(10), damage_reported_on=days_ago(3))

    result = evaluate_refund(p, TODAY)

    assert (result.eligible, result.rule) == (True, Rule.DAMAGE)
    assert result.amount == Decimal("1200.00")


def test_damage_reported_on_day_8_does_not_count():
    p = order(delivery_date=days_ago(10), damage_reported_on=days_ago(2))

    assert evaluate_refund(p, TODAY).eligible is False


def test_damage_takes_precedence_over_delay():
    p = order(
        delivery_deadline=days_ago(20),
        delivery_date=days_ago(10),
        damage_reported_on=days_ago(9),
    )

    assert evaluate_refund(p, TODAY).rule is Rule.DAMAGE


def test_damage_outside_window_can_still_be_refunded_for_delay():
    p = order(
        delivery_deadline=days_ago(20),
        delivery_date=days_ago(10),
        damage_reported_on=days_ago(1),
    )

    result = evaluate_refund(p, TODAY)

    assert (result.rule, result.amount) == (Rule.DELAY, Decimal("89.90"))


# --- extravio e teto --------------------------------------------------------


def test_loss_refunds_shipping_plus_declared_value():
    p = order(status=Status.LOST, delivery_date=None)

    result = evaluate_refund(p, TODAY)

    assert (result.eligible, result.rule) == (True, Rule.LOSS)
    assert result.amount == Decimal("1289.90")


def test_declared_value_above_cap_is_capped():
    p = order(status=Status.LOST, delivery_date=None, declared_value=Decimal("9000.00"))

    result = evaluate_refund(p, TODAY)

    assert result.amount == DECLARED_VALUE_CAP + Decimal("89.90")


# --- negativas --------------------------------------------------------------


def test_already_refunded_order_gets_no_second_refund():
    p = order(status=Status.LOST, delivery_date=None, refund_id="RMB-7")

    result = evaluate_refund(p, TODAY)

    assert (result.eligible, result.rule) == (False, Rule.ALREADY_REFUNDED)
    assert "RMB-7" in result.explanation


def test_on_day_30_a_request_is_still_allowed():
    p = order(delivery_deadline=days_ago(40), delivery_date=days_ago(30))

    assert evaluate_refund(p, TODAY).eligible is True


def test_on_day_31_the_window_is_closed_even_with_delay():
    p = order(delivery_deadline=days_ago(41), delivery_date=days_ago(31))

    result = evaluate_refund(p, TODAY)

    assert (result.eligible, result.rule) == (False, Rule.WINDOW_CLOSED)


def test_canceled_order_gets_no_refund():
    p = order(status=Status.CANCELED, delivery_date=None)

    assert evaluate_refund(p, TODAY).rule is Rule.STATUS_NOT_REFUNDABLE


def test_delivery_in_the_future_is_invalid_data():
    p = order(delivery_date=TODAY + timedelta(days=1))

    with pytest.raises(InvalidOrder):
        evaluate_refund(p, TODAY)


def test_same_input_same_output():
    p = order(status=Status.LOST, delivery_date=None)

    assert evaluate_refund(p, TODAY) == evaluate_refund(p, TODAY)


# --- leitura do payload da API ----------------------------------------------

PAYLOAD = {
    "order_id": "LBR-1001",
    "status": "delivered",
    "delivery_deadline": "2026-11-20",
    "delivery_date": "2026-11-28",
    "damage_reported_on": None,
    "shipping_cost": "0.10",
    "declared_value": "0.20",
    "refund_id": None,
    "recipient": {"name": "Ana", "cpf": "123.456.789-09"},
}


def test_from_api_reads_money_as_exact_decimal():
    p = Order.from_api(PAYLOAD)

    # Com float, 0.10 + 0.20 daria 0.30000000000000004.
    assert p.shipping_cost + p.declared_value == Decimal("0.30")
    assert p.delivery_date == date(2026, 11, 28)


def test_from_api_keeps_no_personal_data():
    assert not hasattr(Order.from_api(PAYLOAD), "recipient")


@pytest.mark.parametrize(
    "change",
    [
        {"status": "teletransportado"},
        {"delivery_deadline": "20/11/2026"},
        {"shipping_cost": "oitenta"},
        {"shipping_cost": 89.9},
        {"declared_value": "-1.00"},
        {"delivery_date": None},
    ],
)
def test_from_api_rejects_malformed_payload(change):
    with pytest.raises(InvalidOrder):
        Order.from_api(PAYLOAD | change)


def test_from_api_rejects_payload_missing_a_required_field():
    incomplete = {k: v for k, v in PAYLOAD.items() if k != "shipping_cost"}

    with pytest.raises(InvalidOrder):
        Order.from_api(incomplete)


@pytest.mark.parametrize(
    ("amount", "expected"),
    [
        ("89.9", "R$ 89,90"),
        ("5120", "R$ 5.120,00"),
        ("0.5", "R$ 0,50"),
        ("1234567.891", "R$ 1.234.567,89"),
    ],
)
def test_formats_amount_in_brl(amount, expected):
    assert format_brl(Decimal(amount)) == expected
