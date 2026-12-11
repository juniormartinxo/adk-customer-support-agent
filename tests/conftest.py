import os

import pytest


def pytest_collection_modifyitems(config, items):
    """Pula os testes que chamam o Gemini quando não há chave (caso do CI)."""
    if os.environ.get("GOOGLE_API_KEY"):
        return
    pular = pytest.mark.skip(reason="sem GOOGLE_API_KEY: teste com modelo real não roda")
    for item in items:
        if "requer_chave_api" in item.keywords:
            item.add_marker(pular)
