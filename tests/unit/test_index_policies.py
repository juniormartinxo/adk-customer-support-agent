"""Conversão de Markdown para HTML usada na indexação do Agent Search."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "index_policies", ROOT / "infra" / "agent_search" / "index_policies.py"
)
index_policies = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(index_policies)


def test_headings_paragraphs_and_wrapped_lines():
    title, page = index_policies.to_html(
        "# Política de teste\n\n## Seção A\n\nPrimeira linha\ncontinua aqui.\n\nOutro parágrafo.\n"
    )
    assert title == "Política de teste"
    assert "<title>Política de teste</title>" in page
    assert "<h1>Política de teste</h1><h2>Seção A</h2>" in page
    assert "<p>Primeira linha continua aqui.</p><p>Outro parágrafo.</p>" in page


def test_numbered_list_with_continuation_and_escaping():
    _, page = index_policies.to_html("# T\n\nAntes:\n\n1. Item <um>\n   segue.\n2. Item dois.\n")
    assert "<p>Antes:</p><ol><li>Item &lt;um&gt; segue.</li><li>Item dois.</li></ol>" in page


def test_every_policy_file_has_a_title_and_keeps_its_sections():
    for file in sorted(index_policies.POLICIES_DIR.glob("*.md")):
        markdown = file.read_text(encoding="utf-8")
        title, page = index_policies.to_html(markdown)
        assert title, file.name
        assert page.count("<h2>") == markdown.count("\n## "), file.name
