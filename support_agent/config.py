"""Configuração lida de variáveis de ambiente.

Segredo não tem valor padrão: se faltar, o erro aparece na primeira chamada, com
o nome da variável, em vez de o agente rodar com um token de brinquedo.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

POLICY_BACKENDS = ("local", "vertex")
POLICIES_DIR = Path(__file__).resolve().parent.parent / "docs" / "politicas"
# Versão fixa, e não o alias "gemini-flash-latest": o alias muda de modelo sem
# aviso, e os evals deixariam de ser comparáveis de um dia para o outro.
DEFAULT_MODEL = "gemini-3.5-flash-lite"
# O cliente de toda conversa da demonstração. Em produção, viria da identidade
# autenticada de quem conversa; aqui é fixo, e o que se demonstra é o caminho:
# servidor -> estado da sessão -> tool -> API, sem passar pelo modelo.
DEMO_CUSTOMER_ID = "CLI-0001"
# Chave do estado da sessão onde o servidor guarda o cliente.
CUSTOMER_STATE_KEY = "customer_id"
# Teto de chamadas ao modelo em uma mensagem (o padrão do ADK é 500). Nos eval
# sets, cada mensagem usa duas; pedir o reembolso usa três.
MAX_MODEL_CALLS_PER_MESSAGE = 8
# A API do Gemini recusa prazo menor que 10 segundos.
MIN_MODEL_TIMEOUT_S = 10.0


class ConfigError(RuntimeError):
    """Variável de ambiente ausente ou inválida."""


@dataclass(frozen=True)
class Config:
    api_base_url: str
    # repr=False: o token não aparece se alguém logar o objeto de configuração.
    api_token: str = field(repr=False)
    api_timeout_s: float
    api_max_attempts: int
    policies_backend: str
    policies_dir: Path
    vertex_datastore: str | None


def _number(env: Mapping[str, str], name: str, default: str, kind: type) -> float | int:
    raw = env.get(name, default)
    try:
        value = kind(raw)
    except ValueError as error:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from error
    if value <= 0:
        raise ConfigError(f"{name} must be greater than zero, got {raw!r}")
    return value


def load_config(env: Mapping[str, str] | None = None) -> Config:
    """Lê a configuração do ambiente (ou do mapa recebido, nos testes)."""
    env = os.environ if env is None else env

    token = env.get("API_TOKEN", "").strip()
    if not token:
        raise ConfigError("Set API_TOKEN (corporate API token)")

    backend = env.get("POLICIES_BACKEND", "local").strip().lower()
    if backend not in POLICY_BACKENDS:
        raise ConfigError(f"POLICIES_BACKEND must be one of {POLICY_BACKENDS}, got {backend!r}")

    datastore = env.get("VERTEX_SEARCH_DATASTORE", "").strip() or None
    if backend == "vertex" and datastore is None:
        raise ConfigError("POLICIES_BACKEND=vertex requires VERTEX_SEARCH_DATASTORE")

    return Config(
        api_base_url=env.get("API_BASE_URL", "http://localhost:8001").rstrip("/"),
        api_token=token,
        api_timeout_s=_number(env, "API_TIMEOUT_S", "5", float),
        api_max_attempts=_number(env, "API_MAX_ATTEMPTS", "3", int),
        policies_backend=backend,
        policies_dir=Path(env.get("POLICIES_DIR") or POLICIES_DIR),
        vertex_datastore=datastore,
    )


@dataclass(frozen=True)
class ServerSettings:
    """Como o servidor de main.py fica exposto."""

    web_ui: bool
    access_password: str | None = field(repr=False)
    # Orçamento de requisições à API, do servidor inteiro (support_agent/limits.py).
    requests_per_minute: int
    requests_per_day: int
    # Por IP de visitante; só vale com proxy_secret, quando o IP é confiável.
    requests_per_visitor_per_minute: int
    requests_per_visitor_per_day: int
    # Segredo que o Worker do Cloudflare manda; com ele, o run.app direto é recusado.
    proxy_secret: str | None = field(repr=False)
    # Teto de chamadas ao modelo em uma mensagem; o padrão do ADK é 500.
    max_model_calls_per_message: int


def load_server_settings(env: Mapping[str, str] | None = None) -> ServerSettings:
    """Interface do ADK e senha de acesso.

    O padrão é o fechado: sem WEB_UI, a interface do ADK fica desligada e só as
    rotas da página respondem. Com senha, o servidor está na internet, e a
    interface do ADK não sobe junto: ela mostra as conversas de todos.
    """
    env = os.environ if env is None else env
    web_ui = env.get("WEB_UI", "false").strip().lower() == "true"
    password = env.get("ACCESS_PASSWORD", "").strip() or None
    if web_ui and password:
        raise ConfigError(
            "WEB_UI=true is for the developer machine; with ACCESS_PASSWORD set, use WEB_UI=false"
        )
    return ServerSettings(
        web_ui=web_ui,
        access_password=password,
        requests_per_minute=_number(env, "API_REQUESTS_PER_MINUTE", "20", int),
        requests_per_day=_number(env, "API_REQUESTS_PER_DAY", "300", int),
        # Uma conversa de demonstração tem perto de 10 mensagens.
        requests_per_visitor_per_minute=_number(
            env, "API_REQUESTS_PER_VISITOR_PER_MINUTE", "10", int
        ),
        requests_per_visitor_per_day=_number(env, "API_REQUESTS_PER_VISITOR_PER_DAY", "60", int),
        proxy_secret=env.get("PROXY_SECRET", "").strip() or None,
        # Nos eval sets, cada mensagem usa uma tool: duas chamadas ao modelo.
        # Pedir o reembolso usa duas tools antes da confirmação: três. 8 dá
        # folga e corta um modelo que entre em laço chamando tools.
        max_model_calls_per_message=_number(
            env, "MAX_MODEL_CALLS_PER_MESSAGE", str(MAX_MODEL_CALLS_PER_MESSAGE), int
        ),
    )


def configured_model(env: Mapping[str, str] | None = None) -> str:
    """Nome do modelo. Fica fora de Config porque é lido no import do agente,
    quando o token da API ainda pode não existir (por exemplo, nos testes)."""
    env = os.environ if env is None else env
    return env.get("MODEL", "").strip() or DEFAULT_MODEL


def model_timeout_s(env: Mapping[str, str] | None = None) -> float:
    """Prazo de cada chamada ao modelo. Sem prazo, um modelo travado prende a conversa."""
    env = os.environ if env is None else env
    return max(float(_number(env, "MODEL_TIMEOUT_S", "30", float)), MIN_MODEL_TIMEOUT_S)
