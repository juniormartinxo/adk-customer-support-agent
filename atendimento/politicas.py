"""Recuperação de trechos das políticas da empresa: uma interface, dois backends.

- IndiceLocal: BM25 em Python puro sobre docs/politicas. Sem embeddings e sem
  serviço externo; é busca por palavra, não por significado.
- VertexAiSearch: usa a busca do Vertex AI Search que vem no ADK
  (DiscoveryEngineSearchTool), chamada de dentro da nossa function tool. A tool
  nativa VertexAiSearchTool não serve aqui: ela só pode ser usada sozinha no
  agente.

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

LIMITE_PADRAO = 3
# Trecho com pontuação abaixo desta fração do melhor resultado é descartado.
CORTE_RELATIVO = 0.5
_K1 = 1.5
_B = 0.75

# Já sem acento, como os tokens.
_PALAVRAS_VAZIAS = frozenset(
    {
        *("a", "o", "as", "os", "um", "uma", "uns", "umas", "de", "do", "da", "dos", "das"),
        *("em", "no", "na", "nos", "nas", "para", "por", "com", "sem", "e", "ou", "que", "se"),
        *("ser", "como", "qual", "quais", "quando", "onde", "meu", "minha", "seu", "sua"),
        *("ao", "aos", "pelo", "pela", "mais", "menos", "ja", "nao", "sim", "tem", "ter", "ha"),
        *("foi", "sao", "esta", "este", "isso", "essa", "esse", "eu", "voce"),
    }
)


class ErroDeBusca(RuntimeError):
    """A busca de políticas falhou (backend fora do ar, sem permissão etc.)."""


@dataclass(frozen=True)
class Trecho:
    fonte: str
    titulo: str
    texto: str


class Buscador(Protocol):
    async def buscar(self, pergunta: str, limite: int = LIMITE_PADRAO) -> list[Trecho]: ...


def tokens(texto: str) -> list[str]:
    """Minúsculas, sem acento, sem palavras vazias e cortadas em 5 letras.

    O corte é um radical tosco: faz "atrasado" e "atraso" virarem "atras". Erra
    em palavras curtas parecidas, mas dispensa uma biblioteca de stemming.
    """
    sem_acento = unicodedata.normalize("NFKD", texto.lower()).encode("ascii", "ignore").decode()
    return [
        palavra[:5]
        for palavra in re.findall(r"[a-z0-9]+", sem_acento)
        if palavra not in _PALAVRAS_VAZIAS and len(palavra) > 1
    ]


class IndiceLocal:
    """BM25 sobre as seções ("## ...") dos arquivos .md de uma pasta."""

    def __init__(self, pasta: Path):
        self._trechos: list[Trecho] = []
        for arquivo in sorted(pasta.glob("*.md")):
            self._trechos.extend(_secoes(arquivo))
        if not self._trechos:
            raise ErroDeBusca(f"nenhuma política encontrada em {pasta}")

        self._frequencias = [Counter(tokens(f"{t.titulo} {t.texto}")) for t in self._trechos]
        self._tamanhos = [sum(f.values()) for f in self._frequencias]
        self._tamanho_medio = sum(self._tamanhos) / len(self._tamanhos)
        # Em quantos trechos cada termo aparece.
        self._documentos_com = Counter(termo for f in self._frequencias for termo in f)

    async def buscar(self, pergunta: str, limite: int = LIMITE_PADRAO) -> list[Trecho]:
        termos = set(tokens(pergunta))
        pontuados = sorted(
            ((self._pontuar(termos, i), i) for i in range(len(self._trechos))),
            reverse=True,
        )
        melhor = pontuados[0][0]
        if melhor <= 0:
            return []
        return [
            self._trechos[i]
            for pontos, i in pontuados[:limite]
            if pontos >= melhor * CORTE_RELATIVO
        ]

    def _pontuar(self, termos: set[str], i: int) -> float:
        total = len(self._trechos)
        pontos = 0.0
        for termo in termos:
            frequencia = self._frequencias[i].get(termo, 0)
            if not frequencia:
                continue
            com_termo = self._documentos_com[termo]
            raridade = math.log(1 + (total - com_termo + 0.5) / (com_termo + 0.5))
            normalizado = 1 - _B + _B * self._tamanhos[i] / self._tamanho_medio
            pontos += raridade * frequencia * (_K1 + 1) / (frequencia + _K1 * normalizado)
        return pontos


def _secoes(arquivo: Path) -> list[Trecho]:
    """Quebra o markdown em um trecho por seção de segundo nível."""
    titulo_do_documento = arquivo.stem
    secao = ""
    linhas: list[str] = []
    trechos: list[Trecho] = []

    def fechar() -> None:
        texto = " ".join(" ".join(linhas).split())
        if texto:
            titulo = f"{titulo_do_documento}: {secao}" if secao else titulo_do_documento
            trechos.append(Trecho(fonte=arquivo.name, titulo=titulo, texto=texto))

    for linha in arquivo.read_text(encoding="utf-8").splitlines():
        if linha.startswith("# "):
            titulo_do_documento = linha[2:].strip()
        elif linha.startswith("## "):
            fechar()
            secao = linha[3:].strip()
            linhas = []
        else:
            linhas.append(linha)
    fechar()
    return trechos


class VertexAiSearch:
    """Mesmo contrato do índice local, em cima do Vertex AI Search.

    Não foi executado contra um data store real neste projeto; só o adaptador
    tem teste, com uma busca de mentira no formato que o ADK devolve.
    """

    def __init__(self, datastore: str, buscar: Callable[[str], dict[str, Any]] | None = None):
        if buscar is None:
            # Exige o extra "gcp" (google-cloud-discoveryengine) e credenciais do
            # Google Cloud. O import fica aqui para o modo local não depender dele.
            from google.adk.tools.discovery_engine_search_tool import DiscoveryEngineSearchTool

            buscar = DiscoveryEngineSearchTool(data_store_id=datastore).discovery_engine_search
        self._buscar = buscar

    async def buscar(self, pergunta: str, limite: int = LIMITE_PADRAO) -> list[Trecho]:
        # O cliente do Discovery Engine usado pelo ADK é síncrono.
        resposta = await asyncio.to_thread(self._buscar, pergunta)
        if resposta.get("status") != "success":
            raise ErroDeBusca(str(resposta.get("error_message", "erro sem detalhe")))
        return [
            Trecho(
                fonte=resultado.get("url") or resultado.get("title") or "vertex-ai-search",
                titulo=resultado.get("title", ""),
                texto=resultado.get("content", ""),
            )
            for resultado in resposta.get("results", [])[:limite]
        ]


def criar_buscador(config: Config) -> Buscador:
    return _buscador(config.politicas_backend, config.politicas_dir, config.vertex_datastore)


@lru_cache(maxsize=4)
def _buscador(backend: str, pasta: Path, datastore: str | None) -> Buscador:
    # Em cache: o índice local é montado uma vez por processo.
    if backend == "vertex":
        if datastore is None:
            raise ErroDeBusca("backend vertex sem data store configurado")
        try:
            return VertexAiSearch(datastore)
        except Exception as erro:
            # Extra "gcp" não instalado ou credenciais ausentes.
            raise ErroDeBusca(f"não foi possível iniciar o Vertex AI Search: {erro!r}") from erro
    return IndiceLocal(pasta)
