import pytest

from support_agent.masking import mask, mask_text


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("CPF 123.456.789-09", "CPF ***.***.***-09"),
        ("CPF 12345678909", "CPF ***.***.***-09"),
        ("cpf:123.456.789-09.", "cpf:***.***.***-09."),
        # Digitado com espaços no lugar de ponto e hífen: passava sem máscara.
        ("CPF 123 456 789 09", "CPF ***.***.***-09"),
        ("CPF 123.456.789 09", "CPF ***.***.***-09"),
    ],
)
def test_masks_cpf(raw, expected):
    assert mask_text(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("fale com ana.souza@exemplo.com.br", "fale com a***@exemplo.com.br"),
        ("<joao+tag@mail.exemplo.com>", "<j***@mail.exemplo.com>"),
    ],
)
def test_masks_email(raw, expected):
    assert mask_text(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "(11) 91234-5678",
        "+55 11 91234-5678",
        "+5511912345678",
        "11 91234 5678",
        "(11) 1234-5678",
        "1112345678",
        # O 9 do celular separado do resto: passava sem máscara.
        "11 9 1234 5678",
        "(11) 9 1234-5678",
        "+55 11 9 1234 5678",
    ],
)
def test_masks_phone_in_several_formats(raw):
    assert mask_text(f"tel {raw}!") == "tel (**) *****-5678!"


def test_masks_several_values_in_one_text():
    text = "Ana, CPF 123.456.789-09, ana@exemplo.com, (11) 91234-5678"

    assert mask_text(text) == "Ana, CPF ***.***.***-09, a***@exemplo.com, (**) *****-5678"


@pytest.mark.parametrize(
    "text",
    [
        "pedido LBR-1001 entregue em 2026-11-28",
        "frete de R$ 89.90 e valor declarado de R$ 1200.00",
        "2026-12-11T14:02:33.120+00:00",
        "chave 3f2b8c1e-7a4d-4e9b-9c55-0a1b2c3d4e5f",
        "prazo de 30 dias e teto de 5000.00",
        "lotes 100 200 300 e 400",
        "pedidos LBR-1001 LBR-1002 LBR-1003",
    ],
)
def test_leaves_non_personal_data_alone(text):
    assert mask_text(text) == text


def test_masking_twice_gives_the_same_result():
    once = mask_text("123.456.789-09 ana@exemplo.com (11) 91234-5678")

    assert mask_text(once) == once


def test_masks_nested_structure_without_changing_the_original():
    original = {
        "order_id": "LBR-1001",
        "shipping_cost": "89.90",
        "attempts": 2,
        "recipient": {
            "name": "Ana Souza",
            "cpf": "12345678909",
            "contatos": ["ana@exemplo.com", "(11) 91234-5678"],
        },
    }

    masked = mask(original)

    assert masked == {
        "order_id": "LBR-1001",
        "shipping_cost": "89.90",
        "attempts": 2,
        "recipient": {
            "name": "Ana Souza",
            "cpf": "***.***.***-09",
            "contatos": ["a***@exemplo.com", "(**) *****-5678"],
        },
    }
    assert original["recipient"]["cpf"] == "12345678909"
