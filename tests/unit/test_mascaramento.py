import pytest

from atendimento.mascaramento import mascarar, mascarar_texto


@pytest.mark.parametrize(
    ("entrada", "esperado"),
    [
        ("CPF 123.456.789-09", "CPF ***.***.***-09"),
        ("CPF 12345678909", "CPF ***.***.***-09"),
        ("cpf:123.456.789-09.", "cpf:***.***.***-09."),
    ],
)
def test_mascara_cpf(entrada, esperado):
    assert mascarar_texto(entrada) == esperado


@pytest.mark.parametrize(
    ("entrada", "esperado"),
    [
        ("fale com ana.souza@exemplo.com.br", "fale com a***@exemplo.com.br"),
        ("<joao+tag@mail.exemplo.com>", "<j***@mail.exemplo.com>"),
    ],
)
def test_mascara_email(entrada, esperado):
    assert mascarar_texto(entrada) == esperado


@pytest.mark.parametrize(
    "entrada",
    [
        "(11) 91234-5678",
        "+55 11 91234-5678",
        "+5511912345678",
        "11 91234 5678",
        "(11) 1234-5678",
        "1112345678",
    ],
)
def test_mascara_telefone_em_varios_formatos(entrada):
    assert mascarar_texto(f"tel {entrada}!") == "tel (**) *****-5678!"


def test_mascara_varios_dados_no_mesmo_texto():
    texto = "Ana, CPF 123.456.789-09, ana@exemplo.com, (11) 91234-5678"

    assert mascarar_texto(texto) == "Ana, CPF ***.***.***-09, a***@exemplo.com, (**) *****-5678"


@pytest.mark.parametrize(
    "texto",
    [
        "pedido LBR-1001 entregue em 2026-11-28",
        "frete de R$ 89.90 e valor declarado de R$ 1200.00",
        "2026-12-11T14:02:33.120+00:00",
        "chave 3f2b8c1e-7a4d-4e9b-9c55-0a1b2c3d4e5f",
        "prazo de 30 dias e teto de 5000.00",
    ],
)
def test_nao_mexe_no_que_nao_e_dado_pessoal(texto):
    assert mascarar_texto(texto) == texto


def test_mascarar_duas_vezes_da_o_mesmo_resultado():
    uma_vez = mascarar_texto("123.456.789-09 ana@exemplo.com (11) 91234-5678")

    assert mascarar_texto(uma_vez) == uma_vez


def test_mascara_estrutura_aninhada_sem_alterar_a_original():
    original = {
        "pedido_id": "LBR-1001",
        "valor_frete": "89.90",
        "tentativas": 2,
        "destinatario": {
            "nome": "Ana Souza",
            "cpf": "12345678909",
            "contatos": ["ana@exemplo.com", "(11) 91234-5678"],
        },
    }

    mascarado = mascarar(original)

    assert mascarado == {
        "pedido_id": "LBR-1001",
        "valor_frete": "89.90",
        "tentativas": 2,
        "destinatario": {
            "nome": "Ana Souza",
            "cpf": "***.***.***-09",
            "contatos": ["a***@exemplo.com", "(**) *****-5678"],
        },
    }
    assert original["destinatario"]["cpf"] == "12345678909"
