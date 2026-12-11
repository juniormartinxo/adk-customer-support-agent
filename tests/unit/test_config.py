import pytest

from atendimento.config import (
    ErroDeConfiguracao,
    carregar_config,
    modelo_configurado,
    timeout_do_modelo_s,
)


def test_valores_padrao_com_o_minimo():
    config = carregar_config({"API_TOKEN": "t0k3n"})

    assert config.api_base_url == "http://localhost:8001"
    assert config.api_timeout_s == 5.0
    assert config.api_max_tentativas == 3
    assert config.politicas_backend == "local"


def test_sem_token_falha_dizendo_qual_variavel_falta():
    with pytest.raises(ErroDeConfiguracao, match="API_TOKEN"):
        carregar_config({})


def test_token_nao_aparece_no_repr():
    config = carregar_config({"API_TOKEN": "segredo-123"})

    assert "segredo-123" not in repr(config)


def test_backend_vertex_exige_serving_config():
    with pytest.raises(ErroDeConfiguracao, match="VERTEX_SEARCH_DATASTORE"):
        carregar_config({"API_TOKEN": "t", "POLITICAS_BACKEND": "vertex"})


def test_backend_desconhecido_e_recusado():
    with pytest.raises(ErroDeConfiguracao, match="POLITICAS_BACKEND"):
        carregar_config({"API_TOKEN": "t", "POLITICAS_BACKEND": "elastic"})


@pytest.mark.parametrize("valor", ["abc", "0", "-1"])
def test_timeout_invalido_e_recusado(valor):
    with pytest.raises(ErroDeConfiguracao, match="API_TIMEOUT_S"):
        carregar_config({"API_TOKEN": "t", "API_TIMEOUT_S": valor})


def test_modelo_vem_do_ambiente_ou_do_padrao():
    assert modelo_configurado({"MODELO": "gemini-x"}) == "gemini-x"
    assert modelo_configurado({"MODELO": " "}) == "gemini-3.5-flash-lite"
    assert modelo_configurado({}) == "gemini-3.5-flash-lite"


def test_timeout_do_modelo_nunca_fica_abaixo_do_minimo_da_api():
    assert timeout_do_modelo_s({}) == 30.0
    assert timeout_do_modelo_s({"MODELO_TIMEOUT_S": "3"}) == 10.0


def test_pasta_de_politicas_padrao_existe_no_repositorio():
    assert carregar_config({"API_TOKEN": "t"}).politicas_dir.name == "politicas"
