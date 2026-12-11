import pytest

from support_agent.config import (
    ConfigError,
    configured_model,
    load_config,
    load_server_settings,
    model_timeout_s,
)


def test_defaults_with_the_minimum():
    config = load_config({"API_TOKEN": "t0k3n"})

    assert config.api_base_url == "http://localhost:8001"
    assert config.api_timeout_s == 5.0
    assert config.api_max_attempts == 3
    assert config.policies_backend == "local"


def test_missing_token_fails_naming_the_variable():
    with pytest.raises(ConfigError, match="API_TOKEN"):
        load_config({})


def test_token_is_not_in_repr():
    config = load_config({"API_TOKEN": "segredo-123"})

    assert "segredo-123" not in repr(config)


def test_vertex_backend_requires_serving_config():
    with pytest.raises(ConfigError, match="VERTEX_SEARCH_DATASTORE"):
        load_config({"API_TOKEN": "t", "POLICIES_BACKEND": "vertex"})


def test_unknown_backend_is_rejected():
    with pytest.raises(ConfigError, match="POLICIES_BACKEND"):
        load_config({"API_TOKEN": "t", "POLICIES_BACKEND": "elastic"})


@pytest.mark.parametrize("value", ["abc", "0", "-1"])
def test_invalid_timeout_is_rejected(value):
    with pytest.raises(ConfigError, match="API_TIMEOUT_S"):
        load_config({"API_TOKEN": "t", "API_TIMEOUT_S": value})


def test_model_comes_from_env_or_default():
    assert configured_model({"MODEL": "gemini-x"}) == "gemini-x"
    assert configured_model({"MODEL": " "}) == "gemini-3.5-flash-lite"
    assert configured_model({}) == "gemini-3.5-flash-lite"


def test_model_timeout_never_goes_below_the_api_minimum():
    assert model_timeout_s({}) == 30.0
    assert model_timeout_s({"MODEL_TIMEOUT_S": "3"}) == 10.0


def test_default_policies_dir_exists_in_the_repo():
    assert load_config({"API_TOKEN": "t"}).policies_dir.name == "politicas"


def test_server_starts_closed_by_default():
    # Sem variável nenhuma: sem a interface do ADK e, portanto, só as rotas da
    # página (decisão 39). Um deploy que esqueça WEB_UI não abre nada.
    settings = load_server_settings({})

    assert settings.web_ui is False
    assert settings.access_password is None


def test_dev_ui_on_the_developer_machine():
    assert load_server_settings({"WEB_UI": "true"}).web_ui is True


def test_dev_ui_is_refused_on_an_exposed_server():
    # Senha definida quer dizer servidor na internet. A interface do ADK mostra
    # as conversas de todos e abre as rotas que a lista fecha.
    with pytest.raises(ConfigError, match="WEB_UI"):
        load_server_settings({"WEB_UI": "true", "ACCESS_PASSWORD": "senha-longa"})


def test_access_password_is_not_in_repr():
    settings = load_server_settings({"ACCESS_PASSWORD": " senha-longa "})

    assert settings.access_password == "senha-longa"
    assert "senha-longa" not in repr(settings)


def test_proxy_secret_is_read_and_hidden_from_repr():
    settings = load_server_settings({"PROXY_SECRET": " segredo-do-worker "})

    assert settings.proxy_secret == "segredo-do-worker"
    assert "segredo-do-worker" not in repr(settings)
    assert load_server_settings({}).proxy_secret is None
