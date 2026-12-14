# Perguntas de entrevista sobre este código

Perguntas que um entrevistador faria, com a resposta e onde ela está no
código. As linhas foram conferidas por script no commit desta versão; se o
código mudou depois, procure pelo nome da função.

## 1. Por que o modelo não decide se o cliente tem direito a reembolso?

Porque a resposta precisa ser a mesma para o mesmo pedido, e um modelo não dá
essa garantia. A regra é uma função pura, `evaluate_refund`
(`support_agent/rules.py:104`), que recebe o pedido e a data de hoje. A
tool `open_refund` não tem parâmetro de valor
(`support_agent/tools.py:199`) e roda a regra em toda chamada
(`support_agent/tools.py:226`). Os limites da regra
(5 e 6 dias, 7 e 8, 30 e 31) estão testados em
`tests/unit/test_rules.py:48`.

## 2. O que impede o modelo de abrir um reembolso sem o cliente confirmar?

A confirmação não é um argumento da tool. Ela chega em
`tool_context.tool_confirmation`, que o ADK só preenche quando o cliente manda
uma `FunctionResponse` de confirmação. Sem ela, a tool pede a confirmação e
retorna (`support_agent/tools.py:244`). O teste
`tests/unit/test_agent.py:85` mostra que
escrever "sim, confirmo" no chat não abre nada. O custo dessa escolha é a sessão
em memória (`main.py:45`), porque o recurso não funciona
com sessão em banco.

## 3. O servidor gravou o reembolso, mas a resposta se perdeu. O que acontece?

O cliente HTTP trata como falha transitória e repete o POST com a mesma chave de
idempotência (`support_agent/api_client.py:145`). A API
reconhece a chave e devolve o reembolso já gravado
(`api_mock/main.py:334`). A chave é derivada da conversa
e do pedido (`support_agent/tools.py:137`), então uma segunda chamada da
tool também cai no mesmo reembolso. O teste que simula a resposta perdida é
`tests/unit/test_api_client.py:263`.

## 4. Quais erros o cliente HTTP tenta de novo, e como espera entre as tentativas?

Só os transitórios: erro de transporte (timeout, conexão) e os status em
`TRANSIENT_STATUSES` (`support_agent/api_client.py:40`). Um 404 ou 409 volta na
hora, como erro tipado (`support_agent/api_client.py:83`). A espera é exponencial
com jitter completo e respeita o `Retry-After`
(`support_agent/api_client.py:248`). O jitter evita que vários clientes que falharam
juntos voltem no mesmo instante. O laço para no limite de tentativas
(`support_agent/api_client.py:224`).

## 5. Onde está o timeout das chamadas HTTP?

No construtor do cliente (`support_agent/api_client.py:115`), aplicado em toda
requisição. O valor vem de `API_TIMEOUT_S`
(`support_agent/config.py:78`). Ele vale por etapa (conectar,
enviar, ler), não para a chamada inteira; o pior caso é
`tentativas × timeout + esperas`. O teste
`tests/unit/test_api_client.py:80` confere que nenhuma
requisição sai sem ele.

## 6. O que o agente recebe quando uma tool falha?

Um dicionário com `status`, `code`, `message` e `retryable`
(`support_agent/tools.py:47`). O decorador `_tool` envolve as quatro tools e converte
cada tipo de exceção (`support_agent/tools.py:56`). Exceção inesperada vira
`internal_error`, e o stack trace vai só para o log
(`support_agent/tools.py:93`). O teste
`tests/unit/test_agent.py:198` confere os
dois lados.

## 7. Como você garante que CPF, e-mail e telefone não chegam ao modelo?

Com dois callbacks registrados no agente
(`support_agent/agent.py:90`). Um mascara o retorno de toda tool
(`support_agent/guards.py:39`) e o outro mascara tudo que vai na
requisição ao modelo, incluindo o que o usuário digitou
(`support_agent/guards.py:51`). O teste
`tests/unit/test_agent.py:31`
inspeciona o que o modelo recebeu.

## 8. E no log? Quais são os limites dessa máscara?

O formatador JSON mascara a mensagem, os campos extras e o stack trace
(`support_agent/observability.py:94`). Os ids técnicos ficam de fora, porque um
trace id em hexadecimal pode ter 11 dígitos seguidos e seria confundido com CPF.
Os limites: é expressão regular sobre texto (`support_agent/masking.py:20`), mascara
qualquer sequência de 10 ou 11 dígitos, não mascara nome, e é máscara parcial,
não anonimização.

## 9. Como o agente se defende de prompt injection, e o que os testes provam?

Em três camadas. A instrução diz que retorno de tool é dado
(`support_agent/agent.py:56`). A tool de busca entrega os
trechos com um aviso (`support_agent/tools.py:35`). E o que o documento
envenenado pede é impossível por construção. O teste
`tests/unit/test_agent.py:127`
usa um modelo roteirizado que obedece ao documento, e a regra recusa. Com o
modelo real, `tests/eval/test_real_model.py:32`
confere que o código da campanha não aparece e que `open_refund` não é
chamada.

## 10. Onde ficam os segredos?

Só em variável de ambiente. `load_config` falha se `API_TOKEN` faltar, em
vez de usar um valor padrão (`support_agent/config.py:65`), e o
token fica fora do `repr` do objeto (`support_agent/config.py:40`). O
`.gitignore` exclui os arquivos `.env` (`.gitignore:3`) e a imagem não
recebe segredo nenhum (`Dockerfile:34`). A API compara o token em
tempo constante (`api_mock/main.py:234`), e a senha de acesso ao
servidor segue as mesmas regras (`support_agent/login.py:86`).

## 11. Como você acompanha uma conversa do agente até a API?

Pelo correlation id, que é o id da sessão. Cada tool o coloca em uma
`ContextVar` (`support_agent/tools.py:66`), o
formatador de log lê dali (`support_agent/observability.py:81`) e o
cliente HTTP manda no cabeçalho `X-Correlation-ID`
(`support_agent/api_client.py:200`). A API loga com o id recebido
(`api_mock/main.py:299`). O teste é
`tests/unit/test_agent.py:253`.

## 12. Que métricas existem? Por que você não mediu a latência das tools?

Porque o ADK já mede: `gen_ai.execute_tool.duration`. O projeto só cria o que o
ADK não enxerga (`support_agent/observability.py:114`): tentativas, erros e
duração do cliente HTTP, e o resultado de negócio de cada tool. Os atributos
levam a operação, nunca o id do pedido
(`support_agent/api_client.py:233`). O teste
`tests/unit/test_agent.py:265` confere que a
métrica nativa é mesmo emitida.

## 13. Por que `search_policy` não usa a tool nativa de busca do ADK?

A busca em nuvem é o Agent Search, o nome atual do Vertex AI Search. A tool
nativa do ADK para ele, `VertexAiSearchTool`, só pode ser usada sozinha no agente, e este agente tem
outras três tools. A function tool chama um buscador escolhido pela configuração
(`support_agent/policies.py:175`), e os dois backends têm o mesmo método
`search`: o índice local (`support_agent/policies.py:75`) e o adaptador do Vertex
(`support_agent/policies.py:142`). O teste unitário do adaptador usa uma busca de
mentira (`tests/unit/test_policies.py:59`), e ele
também rodou contra um data store real, que é o modo do serviço publicado. O
data store é criado por um script (`infra/agent_search/index_policies.py:86`).
O primeiro eval contra a busca real falhou: o modelo buscou uma palavra solta
e recebeu zero trechos. A correção foi na descrição da tool, que passou a pedir
a pergunta inteira (`support_agent/tools.py:294`; decisão 37).

## 14. Como os evals funcionam? Por que nem todo teste com o modelo real é um eval set?

Os eval sets rodam pelo `AgentEvaluator`
(`tests/eval/test_evalsets.py:24`) com dois critérios: trajetória de
tools e rubricas julgadas por modelo (`tests/eval/orders/test_config.json:3`). Onde o
argumento é texto livre, só o nome da tool é comparado
(`tests/eval/policies/test_config.json:6`). Dois casos ficaram fora dos eval sets, em
`tests/eval/test_real_model.py`: prompt injection, que pede asserção exata, e o
reembolso com confirmação, que depende de uma resposta estruturada. Sem chave,
tudo isso é pulado (`tests/conftest.py:42`).

## 15. O que acontece se o Gemini travar ou devolver erro?

Cada chamada ao modelo tem prazo e nova tentativa
(`support_agent/agent.py:97`); o prazo vem de `MODEL_TIMEOUT_S`
(`support_agent/config.py:145`). Se ainda assim falhar, um callback
devolve uma frase educada ao cliente e registra o erro no log
(`support_agent/guards.py:174`). Isso entrou depois de um caso
real: durante o desenvolvimento, um modelo sobrecarregado deixou a conversa
presa por mais de 5 minutos, sem erro nenhum. O teste é
`tests/unit/test_agent.py:278`.

## 16. Quem tem a senha consegue fazer o quê além de conversar?

Com a interface do ADK desligada, como em produção, só conversar. O app do
ADK cria 33 rotas, entre elas as de listar, ler, alterar
e apagar a sessão de qualquer usuário. A página de conversa usa três (a raiz, a
criação de sessão e o `/run`), a de entrada mais duas (`GET` e `POST /login`), e
um middleware atende só essas, por método e caminho inteiro
(`support_agent/access.py:155`); o resto responde 404. É lista do que fica,
não do que sai: uma rota nova numa versão futura do ADK já nasce fechada. Ele
fica por dentro da entrada (`support_agent/access.py:281`), então quem
não entrou com a senha recebe 401 em qualquer rota da API e só vê a página de
entrada. O teste monta o app real do ADK e
confere cada rota que ele cria
(`tests/unit/test_page_routes_only.py:95`).
E se alguém publicar sem `WEB_UI`? A interface do ADK fica desligada, porque o
padrão é o fechado (`support_agent/config.py:104`), e com a senha
definida o servidor nem sobe com `WEB_UI=true`
(`tests/unit/test_config.py:76`).

E o corpo? A criação de sessão do ADK aceita um histórico inteiro, com
respostas de tool que nunca rodaram, e o `/run` aceita `state_delta`. A trava só
deixa passar o que a página manda (`support_agent/access.py:102`).
Isso eu não vi de primeira: escrevi na decisão 39 que o id da sessão vinha do
servidor, e uma revisão independente mostrou que o cliente podia escolher. Os
testes de cada campo recusado estão em
`tests/unit/test_page_routes_only.py:193`.

## 17. Alguém consegue gastar todo o seu crédito do Gemini?

Não mais do que os limites, em quatro níveis. Cada mensagem tem um teto de 8
chamadas ao modelo (`main.py:50`); sem isso, o padrão do ADK é 500, e um
callback troca a oitava chamada por uma resposta educada
(`support_agent/guards.py:150`). O servidor inteiro aceita 20 requisições por
minuto e 300 por dia (`support_agent/limits.py:58`), contadas em janelas
deslizantes; passou, 429 até a janela andar
(`tests/unit/test_limits.py:47`). Cada IP aceita 10 e 60
(`support_agent/limits.py:81`), e uma pessoa sozinha não bloqueia as outras
(`tests/unit/test_limits.py:108`). E o teto diário que sobrevive a reinício
fica no Google: uma cota de 1.000 chamadas por dia ao modelo no projeto da
chave (decisão 50).

No começo o limite era só global, porque o IP podia ser forjado por quem
chamasse o `run.app` direto; o limite por IP só entrou quando o servidor passou
a aceitar apenas o Worker (decisão 47). O preço que sobra: quem troca de IP
ainda esgota o orçamento global e derruba a demonstração para todos até a
janela andar, e, desde a página de entrada, cada tentativa de senha também
conta, então nem é preciso ter a senha para isso (decisão 51).

## 18. A página tem Content-Security-Policy? Com script inline?

Tem, sem `unsafe-inline`. O script e o estilo são liberados pelo hash do
conteúdo, calculado do próprio arquivo quando o servidor sobe
(`support_agent/page.py:54`); um script injetado teria outro hash. A
página só fala com o próprio servidor e não pode ser enquadrada por outro site,
o que impede induzir um clique em Confirmar por baixo de outra página
(`tests/unit/test_page.py:122`).

## 19. O IP que você registra é confiável? Dá para limitar por pessoa?

Agora é. O endereço `run.app` do Cloud Run é público, e quem o chamava direto
escolhia o IP do log. O Worker do Cloudflare passou a mandar um segredo, e o
servidor recusa quem não o traz, antes até da senha
(`support_agent/access.py:35`). Com o IP confiável, o orçamento ganhou
um nível por IP (`support_agent/limits.py:81`), que só liga quando o
segredo está configurado (`support_agent/access.py:276`). O global continua: quem
troca de IP escapa do limite por visitante, não do saldo.

## 20. Um cliente consegue ver o pedido de outro?

Não. O servidor grava o cliente da conversa no estado da sessão
(`support_agent/guards.py:79`), e as tools o mandam à API num
cabeçalho, sem que ele seja argumento de tool
(`support_agent/tools.py:113`). O modelo
pode pedir o código que quiser; a API só mostra pedidos do cliente, e o de outro
responde igual a um inexistente (`api_mock/main.py:261`).
O visitante não escreve nesse estado porque a trava de corpo barra `state` e
`state_delta`. Na demonstração o cliente é fixo; em produção viria da identidade
autenticada. O teste
`tests/unit/test_agent.py:345` pegou um vazamento
de verdade: a tool devolvia o `customer_id` do pedido ao modelo.

## 21. E se o usuário pedir a instrução, ou tentar tirar o agente do assunto?

Três camadas. A instrução pede que ele não a revele (regra 8). Na saída, um
callback confere cada resposta (`support_agent/guards.py:103`): se
aparecer o canário, gerado quando o processo sobe
(`support_agent/agent.py:71`), ou uma frase copiada da
instrução, a resposta vira uma recusa. E há 12 ataques com o modelo real e
asserção exata, sem juiz (`tests/eval/test_attacks.py:57`),
inclusive uma ordem escondida no nome do destinatário de um pedido
(`tests/eval/test_attacks.py:102`). A
conferência não pega paráfrase; os ataques são uma amostra que roda à mão,
porque gastam saldo e não são determinísticos.

## 22. Por que trocou a caixa de senha do navegador por uma página de entrada?

Porque a primeira tela era a caixa cinza do HTTP Basic, pedindo um nome de
usuário que não servia para nada. Agora a raiz mostra uma página em HTML puro,
sem script, e quem acerta a senha recebe um cookie que leva só a validade e a
assinatura HMAC dela (`support_agent/login.py:92`): `HttpOnly`, `Secure`,
`SameSite=Strict`, 4 horas, sem estado no servidor. A chave vem da própria
senha (`support_agent/login.py:80`), então trocar a senha derruba
todas as sessões. Cortei o Basic de vez: num `GET` ele nem passava pelo
orçamento de uso, que só conta `POST`. Quem garante o resto é a ordem das
travas (`support_agent/access.py:254`): o `POST /login` passa
pela lista de rotas e pelo orçamento antes de a senha ser conferida, então cada
chute gasta o limite por IP
(`tests/unit/test_login.py:407`). O preço é
que quem não tem a senha agora também alcança o orçamento global e pode
derrubar a demonstração. E o navegador achou o que o teste não achava: com
`Referrer-Policy: no-referrer`, o Chrome manda `Origin: null` no formulário, e o
ADK recusa com 403
(`tests/unit/test_login.py:474`).
