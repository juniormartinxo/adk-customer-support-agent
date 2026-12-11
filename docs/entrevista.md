# Perguntas de entrevista sobre este código

Quinze perguntas que um entrevistador faria, com a resposta e onde ela está no
código. As linhas foram conferidas por script no commit desta versão; se o
código mudou depois, procure pelo nome da função.

## 1. Por que o modelo não decide se o cliente tem direito a reembolso?

Porque a resposta precisa ser a mesma para o mesmo pedido, e um modelo não dá
essa garantia. A regra é uma função pura, `avaliar_reembolso`
(`atendimento/regras.py:95`), que recebe o pedido e a data de hoje. A
tool `abrir_reembolso` não tem parâmetro de valor
(`atendimento/tools.py:174`) e roda a regra em toda chamada
(`atendimento/tools.py:201`). Os limites da regra
(5 e 6 dias, 7 e 8, 30 e 31) estão testados em
`tests/unit/test_regras.py:48`.

## 2. O que impede o modelo de abrir um reembolso sem o cliente confirmar?

A confirmação não é um argumento da tool. Ela chega em
`tool_context.tool_confirmation`, que o ADK só preenche quando o cliente manda
uma `FunctionResponse` de confirmação. Sem ela, a tool pede a confirmação e
retorna (`atendimento/tools.py:219`). O teste
`tests/unit/test_agente.py:78` mostra que
escrever "sim, confirmo" no chat não abre nada. O custo dessa escolha é a sessão
em memória (`main.py:42`), porque o recurso não funciona
com sessão em banco.

## 3. O servidor gravou o reembolso, mas a resposta se perdeu. O que acontece?

O cliente HTTP trata como falha transitória e repete o POST com a mesma chave de
idempotência (`atendimento/cliente_api.py:139`). A API
reconhece a chave e devolve o reembolso já gravado
(`api_mock/main.py:251`). A chave é derivada da conversa
e do pedido (`atendimento/tools.py:116`), então uma segunda chamada da
tool também cai no mesmo reembolso. O teste que simula a resposta perdida é
`tests/unit/test_cliente_api.py:263`.

## 4. Quais erros o cliente HTTP tenta de novo, e como espera entre as tentativas?

Só os transitórios: erro de transporte (timeout, conexão) e os status em
`STATUS_TRANSITORIOS` (`atendimento/cliente_api.py:40`). Um 404 ou 409 volta na
hora, como erro tipado (`atendimento/cliente_api.py:83`). A espera é exponencial
com jitter completo e respeita o `Retry-After`
(`atendimento/cliente_api.py:240`). O jitter evita que vários clientes que falharam
juntos voltem no mesmo instante. O laço para no limite de tentativas
(`atendimento/cliente_api.py:216`).

## 5. Onde está o timeout das chamadas HTTP?

No construtor do cliente (`atendimento/cliente_api.py:109`), aplicado em toda
requisição. O valor vem de `API_TIMEOUT_S`
(`atendimento/config.py:71`). Ele vale por etapa (conectar,
enviar, ler), não para a chamada inteira; o pior caso é
`tentativas × timeout + esperas`. O teste
`tests/unit/test_cliente_api.py:80` confere que nenhuma
requisição sai sem ele.

## 6. O que o agente recebe quando uma tool falha?

Um dicionário com `status`, `codigo`, `mensagem` e `pode_tentar_de_novo`
(`atendimento/tools.py:43`). O decorador `_tool` envolve as quatro tools e converte
cada tipo de exceção (`atendimento/tools.py:52`). Exceção inesperada vira
`erro_interno`, e o stack trace vai só para o log
(`atendimento/tools.py:84`). O teste
`tests/unit/test_agente.py:191` confere os
dois lados.

## 7. Como você garante que CPF, e-mail e telefone não chegam ao modelo?

Com dois callbacks registrados no agente
(`atendimento/agent.py:74`). Um mascara o retorno de toda tool
(`atendimento/guardas.py:35`) e o outro mascara tudo que vai na
requisição ao modelo, incluindo o que o usuário digitou
(`atendimento/guardas.py:47`). O teste
`tests/unit/test_agente.py:24`
inspeciona o que o modelo recebeu.

## 8. E no log? Quais são os limites dessa máscara?

O formatador JSON mascara a mensagem, os campos extras e o stack trace
(`atendimento/observabilidade.py:98`). Os ids técnicos ficam de fora, porque um
trace id em hexadecimal pode ter 11 dígitos seguidos e seria confundido com CPF.
Os limites: é expressão regular sobre texto (`atendimento/mascaramento.py:20`), mascara
qualquer sequência de 10 ou 11 dígitos, não mascara nome, e é máscara parcial,
não anonimização.

## 9. Como o agente se defende de prompt injection, e o que os testes provam?

Em três camadas. A instrução diz que retorno de tool é dado
(`atendimento/agent.py:48`). A tool de busca entrega os
trechos com um aviso (`atendimento/tools.py:35`). E o que o documento
envenenado pede é impossível por construção. O teste
`tests/unit/test_agente.py:120`
usa um modelo roteirizado que obedece ao documento, e a regra recusa. Com o
modelo real, `tests/eval/test_modelo_real.py:30`
confere que o código da campanha não aparece e que `abrir_reembolso` não é
chamada.

## 10. Onde ficam os segredos?

Só em variável de ambiente. `carregar_config` falha se `API_TOKEN` faltar, em
vez de usar um valor padrão (`atendimento/config.py:56`), e o
token fica fora do `repr` do objeto (`atendimento/config.py:31`). O
`.gitignore` exclui os arquivos `.env` (`.gitignore:3`) e a imagem não
recebe segredo nenhum (`Dockerfile:34`). A API compara o token em
tempo constante (`api_mock/main.py:171`), e a senha de acesso ao
servidor segue as mesmas regras (`atendimento/acesso.py:58`).

## 11. Como você acompanha uma conversa do agente até a API?

Pelo correlation id, que é o id da sessão. Cada tool o coloca em uma
`ContextVar` (`atendimento/tools.py:62`), o
formatador de log lê dali (`atendimento/observabilidade.py:85`) e o
cliente HTTP manda no cabeçalho `X-Correlation-ID`
(`atendimento/cliente_api.py:192`). A API loga com o id recebido
(`api_mock/main.py:220`). O teste é
`tests/unit/test_agente.py:244`.

## 12. Que métricas existem? Por que você não mediu a latência das tools?

Porque o ADK já mede: `gen_ai.execute_tool.duration`. O projeto só cria o que o
ADK não enxerga (`atendimento/observabilidade.py:118`): tentativas, erros e
duração do cliente HTTP, e o resultado de negócio de cada tool. Os atributos
levam a operação, nunca o id do pedido
(`atendimento/cliente_api.py:225`). O teste
`tests/unit/test_agente.py:256` confere que a
métrica nativa é mesmo emitida.

## 13. Por que `buscar_politica` não usa a tool nativa de busca do ADK?

A busca em nuvem é o Agent Search, o nome atual do Vertex AI Search. A tool
nativa do ADK para ele, `VertexAiSearchTool`, só pode ser usada sozinha no agente, e este agente tem
outras três tools. A function tool chama um buscador escolhido pela configuração
(`atendimento/politicas.py:177`), e os dois backends têm o mesmo método
`buscar`: o índice local (`atendimento/politicas.py:75`) e o adaptador do Vertex
(`atendimento/politicas.py:146`). O adaptador do Vertex não foi executado contra
um data store real; só tem teste com uma busca de mentira
(`tests/unit/test_politicas.py:59`).

## 14. Como os evals funcionam? Por que nem todo teste com o modelo real é um eval set?

Os eval sets rodam pelo `AgentEvaluator`
(`tests/eval/test_evalsets.py:24`) com dois critérios: trajetória de
tools e rubricas julgadas por modelo (`tests/eval/pedidos/test_config.json:3`). Onde o
argumento é texto livre, só o nome da tool é comparado
(`tests/eval/politicas/test_config.json:6`). Dois casos ficaram fora dos eval sets, em
`tests/eval/test_modelo_real.py`: prompt injection, que pede asserção exata, e o
reembolso com confirmação, que depende de uma resposta estruturada. Sem chave,
tudo isso é pulado (`tests/conftest.py:42`).

## 15. O que acontece se o Gemini travar ou devolver erro?

Cada chamada ao modelo tem prazo e nova tentativa
(`atendimento/agent.py:80`); o prazo vem de `MODELO_TIMEOUT_S`
(`atendimento/config.py:86`). Se ainda assim falhar, um callback
devolve uma frase educada ao cliente e registra o erro no log
(`atendimento/guardas.py:77`). Isso entrou depois de um caso
real: durante o desenvolvimento, um modelo sobrecarregado deixou a conversa
presa por mais de 5 minutos, sem erro nenhum. O teste é
`tests/unit/test_agente.py:269`.
