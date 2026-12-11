from google.adk.models.llm_request import LlmRequest
from google.genai import types

from atendimento.guardas import mascarar_antes_do_modelo, mascarar_retorno_da_tool


def test_retorno_da_tool_sai_mascarado():
    retorno = {"status": "ok", "pedido": {"destinatario": {"cpf": "111.444.777-35"}}}

    mascarado = mascarar_retorno_da_tool(None, {}, None, retorno)

    assert mascarado == {"status": "ok", "pedido": {"destinatario": {"cpf": "***.***.***-35"}}}


def test_requisicao_ao_modelo_sai_mascarada_sem_alterar_o_original():
    do_usuario = types.Content(
        role="user", parts=[types.Part(text="meu CPF é 123.456.789-09, e-mail ana@exemplo.com")]
    )
    da_tool = types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    name="consultar_pedido", response={"telefone": "(11) 91234-5678"}
                )
            )
        ],
    )
    do_modelo = types.Content(
        role="model",
        parts=[
            types.Part(
                function_call=types.FunctionCall(
                    name="abrir_reembolso", args={"motivo": "ligar para 11912345678"}
                )
            )
        ],
    )
    requisicao = LlmRequest(contents=[do_usuario, da_tool, do_modelo])

    assert mascarar_antes_do_modelo(None, requisicao) is None

    enviado = requisicao.contents
    assert enviado[0].parts[0].text == "meu CPF é ***.***.***-09, e-mail a***@exemplo.com"
    assert enviado[1].parts[0].function_response.response == {"telefone": "(**) *****-5678"}
    assert enviado[2].parts[0].function_call.args == {"motivo": "ligar para ***.***.***-78"}
    # O que está guardado na sessão continua como o usuário digitou.
    assert do_usuario.parts[0].text == "meu CPF é 123.456.789-09, e-mail ana@exemplo.com"
