from google.adk.models.llm_request import LlmRequest
from google.genai import types

from support_agent.guards import mask_before_model, mask_tool_result


def test_tool_result_is_masked():
    tool_result = {"status": "ok", "order": {"recipient": {"cpf": "111.444.777-35"}}}

    masked = mask_tool_result(None, {}, None, tool_result)

    assert masked == {"status": "ok", "order": {"recipient": {"cpf": "***.***.***-35"}}}


def test_model_request_is_masked_without_changing_the_original():
    from_user = types.Content(
        role="user", parts=[types.Part(text="meu CPF é 123.456.789-09, e-mail ana@exemplo.com")]
    )
    from_tool = types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    name="get_order", response={"phone": "(11) 91234-5678"}
                )
            )
        ],
    )
    from_model = types.Content(
        role="model",
        parts=[
            types.Part(
                function_call=types.FunctionCall(
                    name="open_refund", args={"reason": "ligar para 11912345678"}
                )
            )
        ],
    )
    request = LlmRequest(contents=[from_user, from_tool, from_model])

    assert mask_before_model(None, request) is None

    sent = request.contents
    assert sent[0].parts[0].text == "meu CPF é ***.***.***-09, e-mail a***@exemplo.com"
    assert sent[1].parts[0].function_response.response == {"phone": "(**) *****-5678"}
    assert sent[2].parts[0].function_call.args == {"reason": "ligar para ***.***.***-78"}
    # O que está guardado na sessão continua como o usuário digitou.
    assert from_user.parts[0].text == "meu CPF é 123.456.789-09, e-mail ana@exemplo.com"
