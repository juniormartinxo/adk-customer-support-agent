"""Configuração lida de variáveis de ambiente.

Segredo não tem valor padrão: se faltar, o erro aparece na primeira chamada, com
o nome da variável, em vez de o agente rodar com um token de brinquedo.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

BACKENDS_DE_POLITICAS = ("local", "vertex")
PASTA_DE_POLITICAS = Path(__file__).resolve().parent.parent / "docs" / "politicas"
# Versão fixa, e não o alias "gemini-flash-latest": o alias muda de modelo sem
# aviso, e os evals deixariam de ser comparáveis de um dia para o outro.
MODELO_PADRAO = "gemini-3.5-flash-lite"
# A API do Gemini recusa prazo menor que 10 segundos.
TIMEOUT_MINIMO_DO_MODELO_S = 10.0


class ErroDeConfiguracao(RuntimeError):
    """Variável de ambiente ausente ou inválida."""


@dataclass(frozen=True)
class Config:
    api_base_url: str
    # repr=False: o token não aparece se alguém logar o objeto de configuração.
    api_token: str = field(repr=False)
    api_timeout_s: float
    api_max_tentativas: int
    politicas_backend: str
    politicas_dir: Path
    vertex_datastore: str | None


def _numero(env: Mapping[str, str], nome: str, padrao: str, tipo: type) -> float | int:
    bruto = env.get(nome, padrao)
    try:
        valor = tipo(bruto)
    except ValueError as erro:
        raise ErroDeConfiguracao(f"{nome} deve ser um número, veio {bruto!r}") from erro
    if valor <= 0:
        raise ErroDeConfiguracao(f"{nome} deve ser maior que zero, veio {bruto!r}")
    return valor


def carregar_config(env: Mapping[str, str] | None = None) -> Config:
    """Lê a configuração do ambiente (ou do mapa recebido, nos testes)."""
    env = os.environ if env is None else env

    token = env.get("API_TOKEN", "").strip()
    if not token:
        raise ErroDeConfiguracao("Defina API_TOKEN (token da API corporativa)")

    backend = env.get("POLITICAS_BACKEND", "local").strip().lower()
    if backend not in BACKENDS_DE_POLITICAS:
        raise ErroDeConfiguracao(
            f"POLITICAS_BACKEND deve ser um de {BACKENDS_DE_POLITICAS}, veio {backend!r}"
        )

    datastore = env.get("VERTEX_SEARCH_DATASTORE", "").strip() or None
    if backend == "vertex" and datastore is None:
        raise ErroDeConfiguracao("POLITICAS_BACKEND=vertex exige VERTEX_SEARCH_DATASTORE")

    return Config(
        api_base_url=env.get("API_BASE_URL", "http://localhost:8001").rstrip("/"),
        api_token=token,
        api_timeout_s=_numero(env, "API_TIMEOUT_S", "5", float),
        api_max_tentativas=_numero(env, "API_MAX_TENTATIVAS", "3", int),
        politicas_backend=backend,
        politicas_dir=Path(env.get("POLITICAS_DIR") or PASTA_DE_POLITICAS),
        vertex_datastore=datastore,
    )


def modelo_configurado(env: Mapping[str, str] | None = None) -> str:
    """Nome do modelo. Fica fora de Config porque é lido no import do agente,
    quando o token da API ainda pode não existir (por exemplo, nos testes)."""
    env = os.environ if env is None else env
    return env.get("MODELO", "").strip() or MODELO_PADRAO


def timeout_do_modelo_s(env: Mapping[str, str] | None = None) -> float:
    """Prazo de cada chamada ao modelo. Sem prazo, um modelo travado prende a conversa."""
    env = os.environ if env is None else env
    return max(float(_numero(env, "MODELO_TIMEOUT_S", "30", float)), TIMEOUT_MINIMO_DO_MODELO_S)
