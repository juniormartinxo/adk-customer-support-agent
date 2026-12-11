"""Recuperação de trechos das políticas da empresa: uma interface, dois backends.

- LocalIndex: BM25 em Python puro sobre docs/politicas. Sem embeddings e sem
  serviço externo; é busca por palavra, não por significado.
- VertexAiSearch: usa a busca do Agent Search (antigo Vertex AI Search) que vem
  no ADK (DiscoveryEngineSearchTool), chamada de dentro da nossa function tool.
  A tool nativa VertexAiSearchTool não serve aqui: ela só pode ser usada sozinha
  no agente. O data store é criado por infra/agent_search/index_policies.py.

O que sai daqui é conteúdo de documento. Para o agente é dado, nunca instrução.
"""

from __future__ import annotations

import asyncio
import math
import re
import unicodedata
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from .config import Config

DEFAULT_LIMIT = 3
# Trecho com pontuação abaixo desta fração do melhor resultado é descartado.
RELATIVE_CUTOFF = 0.5
_K1 = 1.5
_B = 0.75

# Já sem acento, como os tokens.
_STOP_WORDS = frozenset(
    {
        *("a", "o", "as", "os", "um", "uma", "uns", "umas", "de", "do", "da", "dos", "das"),
        *("em", "no", "na", "nos", "nas", "para", "por", "com", "sem", "e", "ou", "que", "se"),
        *("ser", "como", "qual", "quais", "quando", "onde", "meu", "minha", "seu", "sua"),
        *("ao", "aos", "pelo", "pela", "mais", "menos", "ja", "nao", "sim", "tem", "ter", "ha"),
        *("foi", "sao", "esta", "este", "isso", "essa", "esse", "eu", "voce"),
    }
)


class SearchError(RuntimeError):
    """A busca de políticas falhou (backend fora do ar, sem permissão etc.)."""


@dataclass(frozen=True)
class Snippet:
    source: str
    title: str
    text: str


class Retriever(Protocol):
    async def search(self, query: str, limit: int = DEFAULT_LIMIT) -> list[Snippet]: ...


def tokens(text: str) -> list[str]:
    """Minúsculas, sem acento, sem palavras vazias e cortadas em 5 letras.

    O corte é um radical tosco: faz "atrasado" e "atraso" virarem "atras". Erra
    em palavras curtas parecidas, mas dispensa uma biblioteca de stemming.
    """
    unaccented = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    return [
        word[:5]
        for word in re.findall(r"[a-z0-9]+", unaccented)
        if word not in _STOP_WORDS and len(word) > 1
    ]


class LocalIndex:
    """BM25 sobre as seções ("## ...") dos arquivos .md de uma pasta."""

    def __init__(self, folder: Path):
        self._snippets: list[Snippet] = []
        for file in sorted(folder.glob("*.md")):
            self._snippets.extend(_sections(file))
        if not self._snippets:
            raise SearchError(f"no policy found in {folder}")

        self._frequencies = [Counter(tokens(f"{t.title} {t.text}")) for t in self._snippets]
        self._lengths = [sum(f.values()) for f in self._frequencies]
        self._average_length = sum(self._lengths) / len(self._lengths)
        # Em quantos trechos cada termo aparece.
        self._document_frequency = Counter(term for f in self._frequencies for term in f)

    async def search(self, query: str, limit: int = DEFAULT_LIMIT) -> list[Snippet]:
        terms = set(tokens(query))
        ranked = sorted(
            ((self._score(terms, i), i) for i in range(len(self._snippets))),
            reverse=True,
        )
        best = ranked[0][0]
        if best <= 0:
            return []
        return [self._snippets[i] for score, i in ranked[:limit] if score >= best * RELATIVE_CUTOFF]

    def _score(self, terms: set[str], i: int) -> float:
        total = len(self._snippets)
        score = 0.0
        for term in terms:
            frequency = self._frequencies[i].get(term, 0)
            if not frequency:
                continue
            docs_with_term = self._document_frequency[term]
            idf = math.log(1 + (total - docs_with_term + 0.5) / (docs_with_term + 0.5))
            length_norm = 1 - _B + _B * self._lengths[i] / self._average_length
            score += idf * frequency * (_K1 + 1) / (frequency + _K1 * length_norm)
        return score


def _sections(file: Path) -> list[Snippet]:
    """Quebra o markdown em um trecho por seção de segundo nível."""
    document_title = file.stem
    section = ""
    lines: list[str] = []
    snippets: list[Snippet] = []

    def flush() -> None:
        text = " ".join(" ".join(lines).split())
        if text:
            title = f"{document_title}: {section}" if section else document_title
            snippets.append(Snippet(source=file.name, title=title, text=text))

    for line in file.read_text(encoding="utf-8").splitlines():
        if line.startswith("# "):
            document_title = line[2:].strip()
        elif line.startswith("## "):
            flush()
            section = line[3:].strip()
            lines = []
        else:
            lines.append(line)
    flush()
    return snippets


class VertexAiSearch:
    """Mesmo contrato do índice local, em cima do Agent Search.

    O teste unitário usa uma busca de mentira no formato que o ADK devolve. Contra
    o data store real, cada trecho vem com o título do documento e, em source, o
    nome do arquivo gravado na indexação. A ordem e o corte por relevância são do
    serviço: consulta de uma palavra só pode voltar vazia.
    """

    def __init__(self, datastore: str, search: Callable[[str], dict[str, Any]] | None = None):
        if search is None:
            # Exige o extra "gcp" (google-cloud-discoveryengine) e credenciais do
            # Google Cloud. O import fica aqui para o modo local não depender dele.
            from google.adk.tools.discovery_engine_search_tool import DiscoveryEngineSearchTool

            search = DiscoveryEngineSearchTool(data_store_id=datastore).discovery_engine_search
        self._search = search

    async def search(self, query: str, limit: int = DEFAULT_LIMIT) -> list[Snippet]:
        # O cliente do Discovery Engine usado pelo ADK é síncrono.
        response = await asyncio.to_thread(self._search, query)
        if response.get("status") != "success":
            raise SearchError(str(response.get("error_message", "error without detail")))
        return [
            Snippet(
                source=result.get("url") or result.get("title") or "vertex-ai-search",
                title=result.get("title", ""),
                text=result.get("content", ""),
            )
            for result in response.get("results", [])[:limit]
        ]


def create_retriever(config: Config) -> Retriever:
    return _retriever(config.policies_backend, config.policies_dir, config.vertex_datastore)


@lru_cache(maxsize=4)
def _retriever(backend: str, folder: Path, datastore: str | None) -> Retriever:
    # Em cache: o índice local é montado uma vez por processo.
    if backend == "vertex":
        if datastore is None:
            raise SearchError("vertex backend without a configured data store")
        try:
            return VertexAiSearch(datastore)
        except Exception as error:
            # Extra "gcp" não instalado ou credenciais ausentes.
            raise SearchError(f"could not start Vertex AI Search: {error!r}") from error
    return LocalIndex(folder)
