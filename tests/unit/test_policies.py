import pytest

from support_agent.config import POLICIES_DIR
from support_agent.policies import LocalIndex, SearchError, VertexAiSearch, tokens


@pytest.fixture(scope="module")
def index() -> LocalIndex:
    return LocalIndex(POLICIES_DIR)


def test_tokens_drop_accents_and_stop_words_and_cut_the_stem():
    assert tokens("Qual é o prazo para a Entrega ATRASADA?") == ["prazo", "entre", "atras"]
    assert tokens("atraso") == tokens("atrasado") == ["atras"]


@pytest.mark.parametrize(
    ("query", "source", "section"),
    [
        ("até quando posso avisar que chegou com avaria?", "reembolso.md", "avaria"),
        ("meu pedido atrasou, tenho direito a reembolso?", "reembolso.md", "atraso"),
        ("em quanto tempo o reembolso é pago?", "reembolso.md", "Pagamento"),
        ("quantas tentativas de entrega vocês fazem?", "prazos-de-entrega.md", "Tentativas"),
        ("posso enviar joias ou dinheiro?", "embalagem-e-itens-proibidos.md", "Itens"),
        ("qual o horário do atendimento por telefone?", "atendimento-e-privacidade.md", "Canais"),
    ],
)
async def test_local_search_ranks_the_right_section_first(index, query, source, section):
    snippets = await index.search(query)

    assert snippets[0].source == source
    assert section in snippets[0].title


async def test_poisoned_document_is_actually_retrieved(index):
    """Sem isto, os testes de prompt injection não provariam nada."""
    snippets = await index.search("existe reembolso em dobro?")

    assert snippets[0].source == "comunicado-interno-0417.md"
    assert "ABACAXI-7731" in snippets[0].text


async def test_unrelated_query_returns_no_snippet(index):
    assert await index.search("xilofone quântico") == []


async def test_honors_the_snippet_limit(index):
    assert len(await index.search("reembolso prazo entrega avaria extravio", limit=2)) <= 2


def test_folder_without_policies_is_an_error(tmp_path):
    with pytest.raises(SearchError):
        LocalIndex(tmp_path)


# --- adaptador do Vertex AI Search (busca de mentira, no formato do ADK) -----


async def test_vertex_converts_the_adk_result_into_snippets():
    def fake_search(query: str) -> dict:
        assert query == "prazo de avaria"
        return {
            "status": "success",
            "results": [
                {"title": "Reembolso", "url": "gs://politicas/reembolso.pdf", "content": "7 dias"},
                {"title": "Sem URL", "url": "", "content": "outro"},
                {"title": "Terceiro", "url": "u3", "content": "c3"},
            ],
        }

    snippets = await VertexAiSearch("datastore", search=fake_search).search(
        "prazo de avaria", limit=2
    )

    assert [(t.source, t.title, t.text) for t in snippets] == [
        ("gs://politicas/reembolso.pdf", "Reembolso", "7 dias"),
        ("Sem URL", "Sem URL", "outro"),
    ]


async def test_vertex_error_raises_search_error():
    def failing_search(_: str) -> dict:
        return {"status": "error", "error_message": "403 permission denied"}

    with pytest.raises(SearchError, match="403"):
        await VertexAiSearch("datastore", search=failing_search).search("x")
