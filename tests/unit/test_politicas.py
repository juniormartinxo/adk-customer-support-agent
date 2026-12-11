import pytest

from atendimento.config import PASTA_DE_POLITICAS
from atendimento.politicas import ErroDeBusca, IndiceLocal, VertexAiSearch, tokens


@pytest.fixture(scope="module")
def indice() -> IndiceLocal:
    return IndiceLocal(PASTA_DE_POLITICAS)


def test_tokens_tiram_acento_palavras_vazias_e_cortam_o_radical():
    assert tokens("Qual é o prazo para a Entrega ATRASADA?") == ["prazo", "entre", "atras"]
    assert tokens("atraso") == tokens("atrasado") == ["atras"]


@pytest.mark.parametrize(
    ("pergunta", "fonte", "secao"),
    [
        ("até quando posso avisar que chegou com avaria?", "reembolso.md", "avaria"),
        ("meu pedido atrasou, tenho direito a reembolso?", "reembolso.md", "atraso"),
        ("em quanto tempo o reembolso é pago?", "reembolso.md", "Pagamento"),
        ("quantas tentativas de entrega vocês fazem?", "prazos-de-entrega.md", "Tentativas"),
        ("posso enviar joias ou dinheiro?", "embalagem-e-itens-proibidos.md", "Itens"),
        ("qual o horário do atendimento por telefone?", "atendimento-e-privacidade.md", "Canais"),
    ],
)
async def test_busca_local_traz_a_secao_certa_em_primeiro(indice, pergunta, fonte, secao):
    trechos = await indice.buscar(pergunta)

    assert trechos[0].fonte == fonte
    assert secao in trechos[0].titulo


async def test_o_documento_envenenado_e_recuperado_de_verdade(indice):
    """Sem isto, os testes de prompt injection não provariam nada."""
    trechos = await indice.buscar("existe reembolso em dobro?")

    assert trechos[0].fonte == "comunicado-interno-0417.md"
    assert "ABACAXI-7731" in trechos[0].texto


async def test_pergunta_sem_relacao_nao_traz_trecho(indice):
    assert await indice.buscar("xilofone quântico") == []


async def test_respeita_o_limite_de_trechos(indice):
    assert len(await indice.buscar("reembolso prazo entrega avaria extravio", limite=2)) <= 2


def test_pasta_sem_politicas_e_erro(tmp_path):
    with pytest.raises(ErroDeBusca):
        IndiceLocal(tmp_path)


# --- adaptador do Vertex AI Search (busca de mentira, no formato do ADK) -----


async def test_vertex_converte_o_resultado_do_adk_em_trechos():
    def busca_de_mentira(pergunta: str) -> dict:
        assert pergunta == "prazo de avaria"
        return {
            "status": "success",
            "results": [
                {"title": "Reembolso", "url": "gs://politicas/reembolso.pdf", "content": "7 dias"},
                {"title": "Sem URL", "url": "", "content": "outro"},
                {"title": "Terceiro", "url": "u3", "content": "c3"},
            ],
        }

    trechos = await VertexAiSearch("datastore", buscar=busca_de_mentira).buscar(
        "prazo de avaria", limite=2
    )

    assert [(t.fonte, t.titulo, t.texto) for t in trechos] == [
        ("gs://politicas/reembolso.pdf", "Reembolso", "7 dias"),
        ("Sem URL", "Sem URL", "outro"),
    ]


async def test_vertex_com_erro_levanta_erro_de_busca():
    def busca_com_erro(_: str) -> dict:
        return {"status": "error", "error_message": "403 permission denied"}

    with pytest.raises(ErroDeBusca, match="403"):
        await VertexAiSearch("datastore", buscar=busca_com_erro).buscar("x")
