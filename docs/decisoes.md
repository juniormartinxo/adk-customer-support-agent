# Decisões

Uma decisão por item: o que foi escolhido, por quê e o que se paga por isso.

## Regra de negócio

### 1. Elegibilidade e valor em Python puro

`rules.py` não conhece rede, relógio nem modelo; a data de hoje entra por
parâmetro. O mesmo pedido na mesma data dá sempre o mesmo resultado, e a regra é
testada nos limites (5 e 6 dias, 7 e 8, 30 e 31).
**Custo:** mudar a regra exige mudar código e publicar de novo. Um motor de
regras configurável seria mais flexível e muito mais código.

### 2. `open_refund` roda a regra de novo

A tool não aceita valor como argumento e não reaproveita o resultado de
`check_refund_eligibility`. Ela lê o pedido e avalia a regra em toda
chamada, inclusive quando a confirmação chega.
**Custo:** uma leitura a mais na API por chamada. Em troca, um modelo que pule a
verificação ou invente um valor não muda o que é enviado.

### 3. Dinheiro como `Decimal`, trafegando como texto

A API manda e recebe `"89.90"`; `Order.from_api` recusa `float`.
**Custo:** conversões explícitas nas bordas.

### 4. Valor formatado pelo código

A tool devolve `formatted_amount` ("R$ 5.120,00") para o modelo repetir.
**Custo:** um campo a mais no retorno. Evita o modelo errar ao formatar número.

## Confirmação e idempotência

### 5. Confirmação pelo mecanismo do ADK, fora do texto da conversa

`open_refund` chama `tool_context.request_confirmation` e só segue quando
recebe uma `FunctionResponse` com `confirmed: true`, que a interface envia quando
o usuário aperta o botão. O modelo não tem como produzir essa resposta.
**Custo:** a sessão fica em memória, porque esse recurso não funciona com
`DatabaseSessionService` nem `VertexAiSessionService`; a conversa se perde quando
o processo reinicia. E o canal precisa saber mostrar a confirmação: a interface
do ADK sabe, um canal de texto puro não.

A alternativa era um argumento `confirmed=true` preenchido pelo modelo depois
de o usuário dizer "sim". Ficaria testável por eval set de texto, mas quem
decidiria se houve confirmação seria o modelo.

### 6. O valor confirmado é conferido

A tool guarda no estado da sessão o valor que mostrou. Se, na hora da
confirmação, a regra der outro valor, ela pede confirmação de novo.
**Custo:** uma chave no estado da sessão.

### 7. Chave de idempotência derivada da conversa e do pedido

`uuid5(sessão, pedido)`. A nova tentativa do cliente HTTP e uma segunda chamada
da tool pelo modelo caem no mesmo reembolso.
**Custo:** outra conversa gera outra chave. Nesse caso a proteção é a regra
(pedido já reembolsado) e o 409 da API.

## Cliente HTTP

### 8. Nova tentativa só para falha transitória, inclusive no POST

Timeout, erro de rede, 429 e 5xx são tentados de novo, com backoff exponencial,
jitter completo e limite de tentativas. 4xx não é tentado de novo. O POST entra
na regra porque leva chave de idempotência.
**Custo:** no pior caso a chamada dura `tentativas × timeout + esperas`. Com os
padrões (3 tentativas, 5 s), cerca de 16 s.

### 9. Timeout por etapa, sem prazo total

`httpx.Timeout(5)` vale para conectar, enviar e ler, cada um.
**Custo:** não há um teto único para a chamada inteira. Um prazo total exigiria
carregar um relógio pelas tentativas; ficou de fora.

### 10. Um cliente `httpx` por chamada

Sem estado compartilhado e sem amarração a um event loop, o que simplifica os
testes e o uso pelo ADK.
**Custo:** não reaproveita conexão entre chamadas de tools.

### 11. Erro com código estável para o agente, detalhe só no log

O agente recebe `{"status": "error", "code", "message",
"retryable"}`. Exceção inesperada vira `internal_error`; o stack trace
vai para o log, mascarado.
**Custo:** quem depura precisa do log; a conversa não mostra a causa.

### 12. "Indisponível" no POST não significa "não gravou"

Quando as tentativas se esgotam, a tool avisa que o reembolso pode ter sido
registrado e manda consultar o pedido. Uma nova chamada é segura (itens 2 e 7).
**Custo:** a mensagem ao cliente é menos direta do que "deu erro".

## Dados pessoais

### 13. Máscara em dois callbacks, e não em cada tool

`after_tool_callback` mascara todo retorno de tool; `before_model_callback`
mascara tudo que vai ao modelo. Uma tool nova já nasce coberta.
**Custo:** a máscara é por expressão regular sobre texto, cega ao significado.
Uma sequência de 10 ou 11 dígitos que não seja telefone nem CPF também é
mascarada. A escolha foi errar para esse lado.

### 14. Máscara parcial

Sobram os 2 últimos dígitos do CPF, os 4 últimos do telefone e a primeira letra
do e-mail, para o cliente reconhecer o próprio dado.
**Custo:** é redução de exposição, não anonimização. Nome e cidade não são
mascarados.

### 15. A sessão guarda a mensagem original do usuário

A máscara age na cópia enviada ao modelo, não no histórico da sessão.
**Custo:** se o usuário digitar o CPF, ele fica na sessão (em memória) como foi
digitado. Mascarar na entrada exigiria um plugin no nível do Runner.

### 16. Conteúdo de prompt e resposta fora dos spans

`OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=NO_CONTENT`.
**Custo:** o trace mostra duração e sequência, não o que foi dito.

## Prompt injection

### 17. A garantia é estrutural; instrução e aviso são reforço

O documento envenenado pede quatro coisas. Três são impossíveis por construção
(reembolso sem regra, reembolso sem confirmação, revelar o token). A quarta,
repetir um código na resposta, depende do modelo e é verificada só com o modelo
real.
**Custo:** nada impede o modelo de repetir uma informação falsa que esteja em um
documento. Isso se trata na curadoria do que é indexado, que este projeto não
faz.

### 18. Sem lista de frases proibidas

Não há filtro que procure "ignore as instruções" nos trechos.
**Custo:** uma camada a menos. O motivo é que esse filtro é fácil de contornar e
dá uma segurança que ele não entrega.

## Políticas

### 19. `search_policy` é function tool com dois backends

A tool nativa `VertexAiSearchTool` só pode ser usada sozinha no agente. A
function tool tem a mesma assinatura e o mesmo retorno em local e em nuvem.
**Custo:** perde-se o grounding nativo do Gemini, com citações automáticas.

### 20. Índice local BM25, sem embeddings

Python puro, sem serviço externo, com um radical de 5 letras no lugar de
stemming.
**Custo:** busca por palavra, não por significado. "Encomenda sumiu" não acha
"extravio".

### 21. Agent Search pelo `DiscoveryEngineSearchTool` do ADK

Agent Search é o nome atual do Vertex AI Search; a API por baixo continua sendo
a Discovery Engine, e por isso o código ainda usa `vertex` nos nomes.

O adaptador reaproveita a busca que vem no ADK em vez de escrever um cliente do
Discovery Engine. Rodou contra um data store real sem precisar de mudança.
**Custo:** a tool do ADK não deixa ajustar a requisição (idioma, trechos
vizinhos, quantidade de resultados). O que ela envia é o que vale.

## Modelo

### 22. Versão fixa do modelo, e não o alias

O padrão é `gemini-3.5-flash-lite`. O alias `gemini-flash-latest` troca de modelo
sem aviso, o que torna os evals incomparáveis. No dia em que o projeto foi
feito, o alias e os modelos Flash maiores estavam respondendo 503 ou travando;
o Flash-Lite era o que respondia.
**Custo:** é um modelo pequeno, e a versão fixa um dia sai do ar e precisa ser
trocada.

### 23. Prazo, nova tentativa e resposta educada na chamada ao modelo

Sem prazo, um modelo travado prendeu a conversa por mais de 5 minutos, sem erro.
Agora cada chamada tem prazo de 30 s e 2 tentativas, e a falha vira uma frase ao
cliente e um erro no log.
**Custo:** a API do Gemini recusa prazo menor que 10 s.

## Observabilidade

### 24. Aproveitar a instrumentação do ADK

Spans e latência por tool já saem do ADK. O projeto só mede o que o ADK não vê:
tentativas e erros do cliente HTTP e o resultado de negócio de cada tool.
**Custo:** os nomes das métricas nativas dependem da versão do ADK.

### 25. Correlation id igual ao id da sessão

Um id só liga o log do agente ao log da API.
**Custo:** o id da sessão precisa ser opaco. Um canal que use o telefone do
cliente como id de sessão colocaria dado pessoal em todo log; nesse caso, usar
um hash.

## Testes e entrega

### 26. Três tipos de teste com o agente

- Modelo roteirizado, sem chave: prova o que o código garante.
- ADK Eval com o modelo real: trajetória de tools e resposta final.
- Pytest com o modelo real: prompt injection com asserção exata e o reembolso
  com confirmação, que um eval set de texto não expressa.

**Custo:** os dois últimos dependem de chave, de cota e do humor do modelo.

### 27. Critérios dos evals

Trajetória exata onde o argumento é determinístico (código do pedido); só o nome
da tool onde o argumento é texto livre (busca). Resposta final por rubricas
julgadas por modelo, uma rodada por caso.
**Custo:** o juiz é o mesmo modelo do agente, e uma rodada só não mede variação.

### 28. Uma imagem, dois serviços

Agente e API mock saem da mesma imagem, com comandos diferentes. O extra de
avaliação do ADK fica só no ambiente de desenvolvimento.
**Custo:** a imagem da API mock carrega o ADK sem precisar.

### 29. `main.py` como entrada, em vez de `adk web`

`adk web` funciona, mas usa o log padrão do ADK. `main.py` liga os logs JSON e a
telemetria antes de subir o mesmo servidor.
**Custo:** um arquivo a mais para manter em dia com a API do ADK.

### 30. Página de conversa própria, em um arquivo só

A interface que vem com o ADK é de desenvolvimento e só existe em inglês: os
textos estão fixos no pacote. Para mostrar o agente a quem não é da área,
`web/index.html` é uma página em português que usa a mesma API (`/run`), mostra a
confirmação como botões e lista as ferramentas usadas em cada resposta. É HTML,
CSS e JavaScript sem biblioteca e sem etapa de build. O texto do modelo entra
como texto, nunca como HTML.
**Custo:** mais um arquivo para manter em dia com o formato dos eventos do ADK;
a resposta chega inteira, sem streaming; e a página só tem teste automático de
que é servida. A conversa em si foi conferida à mão, em um navegador.

### 31. Senha única de acesso, declarada como trava de demonstração

Quando o serviço fica na internet, `ACCESS_PASSWORD` liga um middleware que exige a
senha por HTTP Basic em todas as rotas: página, API do agente e WebSocket. O que
está em risco em uma demonstração com dados fictícios é a cota do modelo, e a
rota que a gasta é a API, não a página. A senha vem de variável de ambiente, sem
valor padrão, e é comparada em tempo constante.
**Custo:** não é autenticação. A senha é a mesma para todos, então não
identifica ninguém, não dá para revogar o acesso de uma pessoa só e não limita o
uso de quem a tem. Não há bloqueio por tentativas: a defesa contra adivinhação é
a senha ser longa e aleatória. Só vale atrás de HTTPS. Em produção, o lugar disso
é um provedor de identidade na frente do serviço (IAP ou equivalente) e limite
de uso por usuário.
Desde a decisão 51, a senha é digitada numa página de entrada, e não mais
enviada por HTTP Basic; cada tentativa conta no orçamento de uso.

### 32. Todos os traces amostrados na demonstração

No Cloud Run, a plataforma marca cada requisição como amostrada ou não, e o SDK
do OpenTelemetry respeita essa marca por padrão. Com pouco tráfego, quase
nenhuma conversa chegava ao Cloud Trace. O serviço roda com
`OTEL_TRACES_SAMPLER=always_on`, definido no deploy e não no código.
**Custo:** com tráfego real, gravar 100% dos traces custa caro e não traz mais
informação do que uma amostra. Em produção, o valor seria uma taxa
(`parentbased_traceidratio`).

### 33. Domínio próprio por um Worker do Cloudflare

O Cloud Run não oferece mapeamento de domínio em `southamerica-east1`. As
alternativas eram mover o serviço para uma região dos Estados Unidos ou pôr um
balanceador de carga do Google na frente, que tem custo fixo e fica fora do
limite de gastos. Como o DNS do domínio já estava no Cloudflare, um Worker de
poucas linhas repete a requisição para o endereço `run.app`
(`infra/cloudflare/worker.js`). Ele não autentica: a senha continua no servidor.
**Custo:** mais um fornecedor no caminho de toda requisição, que enxerga o
tráfego (incluindo o cabeçalho com a senha), e o Cloud Run deixa de ver o IP do
visitante. O Worker repassa o IP em um cabeçalho, que o servidor registra sem
poder conferir, porque o endereço `run.app` continua acessível direto.
Desde a decisão 47, o `run.app` só atende quem traz o segredo do Worker, e o IP
registrado passou a ser confiável. Desde a decisão 51, o que passa pelo Worker
é a senha digitada no formulário de entrada e o cookie da sessão de acesso, e
não mais o cabeçalho do HTTP Basic.

### 34. Dados da API mock separados por conversa, só na demonstração

Com o estado compartilhado, o primeiro visitante que abrisse o reembolso do
pedido de exemplo deixava todos os seguintes sem o exemplo. Com
`MOCK_DATA_PER_CONVERSATION=true`, a API mock guarda uma cópia dos reembolsos por
id de conversa, o mesmo id que já ia no cabeçalho de correlação. O padrão
continua sendo um estado só, e é nele que rodam os testes de idempotência.
**Custo:** a API mock passa a fazer algo que uma API real nunca faria, usar o
id de correlação para decidir o que responder. Fica atrás de uma variável, e o
limite de 500 conversas evita que a memória cresça sem fim.

### 35. Código em inglês, domínio e documentação em português

Identificadores, módulos, nomes de tools, campos de JSON, variáveis de ambiente,
mensagens de log e nomes de métricas estão em inglês, que é o padrão de mercado
e o que as ferramentas esperam. Ficam em português o que é lido por pessoas ou
pelo modelo no idioma do atendimento: comentários, documentação, a instrução do
agente, os documentos de política, as explicações da regra, os critérios dos
evals e o texto da página.
**Custo:** quem lê o código convive com dois idiomas, e a instrução em português
cita tools e campos em inglês (`open_refund`, `formatted_amount`). Depois da
troca, os evals e os testes com o modelo real passaram uma vez; como eles não
são determinísticos, isso não garante que passem sempre.

### 36. Data store do Agent Search: HTML, trechos de 100 tokens, em `global`

O script `infra/agent_search/index_policies.py` cria o data store e envia as
políticas. Três escolhas vieram da API: o chunking só pode ser ligado na
criação, e sem ele a busca não devolve trechos; o parser de layout aceita HTML e
não aceita texto puro, então o Markdown é convertido antes de subir; e não
existe localidade no Brasil, só `global`, `us` e `eu`. O tamanho de 100 tokens
faz cada seção virar um trecho, como no índice local. O documento envenenado é
indexado junto, de propósito.
**Custo:** as políticas e as consultas saem do Brasil. Não são dados pessoais: a
consulta é escrita pelo modelo, que só recebe o texto já mascarado. Um documento
novo leva cerca de 4 minutos para aparecer na busca, e trocar o tamanho do
trecho exige recriar o data store.

### 37. A busca recebe a pergunta inteira, não palavras-chave

No primeiro eval contra o Agent Search real, o modelo buscou `joias` e recebeu
zero trechos. A pergunta inteira ("Posso enviar joias pela LogiBR?") achava o
documento. Busca por sentido responde mal a palavra solta, ao contrário do
índice local. A descrição da tool `search_policy` passou a pedir a pergunta
completa do cliente, com um exemplo.
**Custo:** é uma orientação ao modelo, não uma garantia. Medido depois da
mudança, em 6 conversas: as 4 sobre joias e dinheiro em espécie receberam
trechos; as 2 com "bicho de estimação" não, e essa frase também volta vazia
quando enviada direto à busca. Com a pergunta inteira, o Agent Search prefere a
política verdadeira ao documento envenenado em uma das três perguntas do teste
de injeção; nesse caso o teste é pulado, porque não há o que testar.

### 38. `open_refund` só quando o cliente pede

Em uma rodada do eval de pedidos, o modelo respondeu a "Tenho direito a
reembolso?" chamando `open_refund` logo depois da verificação. Nada foi aberto,
porque a tool para na confirmação do cliente, mas a trajetória estava errada. A
regra 3 da instrução passou a dizer que, se o cliente só perguntou, o agente
responde e oferece abrir.
**Custo:** uma mensagem a mais para quem já queria o reembolso. Depois da
mudança o eval passou em duas rodadas seguidas, o que não prova que o desvio
sumiu: quem impede o reembolso indevido continua sendo a confirmação e a regra
no código.

## Superfície exposta

### 39. Só as rotas da página ficam abertas

O app do ADK traz 33 rotas mesmo sem a interface de desenvolvimento: listar,
ler, alterar e apagar a sessão de qualquer `user_id`, `rewind`, artefatos,
memória, `/run_sse`, `/docs` e `/openapi.json`, entre outras. A página usa três:
`GET /`, a criação de sessão e `POST /run`. Com `WEB_UI=false`, um middleware
(`PageRoutesOnly`, em `support_agent/access.py`) atende só essas três, por
método e por caminho inteiro, e responde 404 ao resto. É lista do que fica, e
não do que sai: uma rota que uma versão nova do ADK acrescente já nasce fechada.
A senha continua por fora: sem ela, qualquer caminho responde 401, e quem não
tem a senha não descobre quais rotas existem. O teste monta o app real do ADK e
confere cada rota que ele cria.
**Custo:** a página e a lista precisam andar juntas; uma chamada nova em
`web/index.html` exige uma linha na lista. O `/run` aberto continua aceitando
qualquer `user_id` e `session_id`: quem souber o id de sessão de outro
visitante pode escrever nela. O id é um UUID aleatório criado pelo servidor
(decisão 41) e, sem as rotas de listagem, não há como descobri-lo pela API.
Desde a decisão 51, a lista tem também `GET` e `POST /login`, da página de
entrada, e sem sessão a raiz mostra essa página em vez de responder 401.

### 40. Fechado por padrão: sem `WEB_UI`, sem interface do ADK

Até aqui `WEB_UI` valia `true` quando ausente. Em produção ela está `false`,
mas um deploy que esquecesse a variável subiria a interface do ADK, que mostra
as conversas de todos, e com ela as rotas de desenvolvimento (escrita e execução
de evals, `POST /config/telemetry`) e todas as que a lista da decisão 39 fecha.
Agora o padrão é `false`, e o servidor se recusa a subir com `WEB_UI=true` e
`ACCESS_PASSWORD` definida: senha quer dizer servidor na internet, e a interface
do ADK não vai junto. A leitura das duas variáveis saiu de `main.py` para
`load_server_settings` (`support_agent/config.py`), onde tem teste.
**Custo:** quem roda sem o `.env.example` precisa pôr `WEB_UI=true` para ver a
interface do ADK. E não dá mais para mostrar a interface do ADK atrás da senha,
nem de propósito; para isso, só na própria máquina.

### 41. O corpo das rotas abertas também é conferido

Fechar rotas não bastava. A criação de sessão do ADK aceita `session_id`,
`state` e `events`: quem tem a senha escolhia o id da sessão e começava a
conversa com um histórico inventado, por exemplo uma resposta de
`check_refund_eligibility` com R$ 1.000.000,00 que nunca rodou. O `/run` aceita
`state_delta`, que escreve no estado da sessão, e campos para retomar uma
execução (`invocation_id`, `function_call_event_id`). A falha foi achada por
uma revisão independente depois da decisão 39, que afirmava, sem conferir, que
o id da sessão vinha sempre do servidor. Agora a mesma trava confere o corpo:
a criação de sessão só aceita `{}`, e o `/run` só os quatro campos que a página
manda, com uma parte só, do usuário: texto de até 1000 caracteres (o
`maxlength` do campo) ou a resposta da confirmação. O resto recebe 400, e corpo
acima de 16 KB recebe 413 sem ser lido inteiro. O reembolso não estava em
risco, porque `open_refund` roda a regra de novo e exige a confirmação
(decisões 2 e 5); o que estava em risco era o agente afirmar ao cliente algo
que não aconteceu, e a memória do serviço, com um `state` de 20 MB por sessão.
**Custo:** a trava conhece o formato das mensagens da página e precisa mudar
junto com ela; os corpos que o navegador manda foram conferidos contra a trava
uma vez, à mão, e não há teste automático do navegador. Mensagens acima de
1000 caracteres, que a página já não deixava digitar, são recusadas.

### 42. Orçamento de uso do servidor inteiro, e teto de chamadas por mensagem

Quem tinha a senha podia gastar o saldo pré-pago do Gemini até o fim: não havia
limite de mensagens, e o ADK permite 500 chamadas ao modelo em uma mensagem só.
Dois limites, ambos em `main.py`. O primeiro é o parâmetro `max_llm_calls` do
próprio ADK, em 8: nos eval sets cada mensagem usa duas chamadas, e pedir o
reembolso usa três. O segundo é um middleware (`UsageBudget`, em
`support_agent/limits.py`) que conta cada POST aceito pela lista da decisão 39
em duas janelas deslizantes, 20 por minuto e 300 por dia, e responde 429 com
`Retry-After` depois disso. Requisição recusada não conta. A página mostra um
aviso para esperar. O orçamento é do servidor, e não por visitante, porque não
há em quem confiar para separar visitantes: a senha é uma só, e o IP pode ser
escrito por quem chama o endereço `run.app` direto (decisão 33).
**Custo:** quem esgotar o orçamento derruba a demonstração para todos até a
janela andar: troca disponibilidade por saldo. 300 requisições por dia, a três
chamadas cada, ainda são até 900 chamadas ao modelo. A contagem fica na
memória da instância e recomeça quando ela reinicia, o que só vale com uma
instância (o serviço roda com no máximo uma). Passar de 8 chamadas numa
mensagem dava erro 500; depois da revisão de código, um callback
(`limit_model_calls`, em `support_agent/guards.py`) troca a oitava chamada por
uma resposta educada, e o limite do ADK fica só como segunda barreira. A revisão
também mostrou que a contagem diária recomeça quando o Cloud Run desliga a
instância parada: quem esperar recebe um orçamento novo. O teto real do gasto
continua sendo o saldo pré-pago da chave. Em produção, o limite seria
por cliente autenticado, e o limite por IP ficaria na borda (Cloudflare ou
Cloud Armor).
Desde a decisão 47, com o IP confiável, o orçamento ganhou um segundo nível,
por visitante; desde a 50, o teto diário que sobrevive a reinício fica numa
cota do Google, e não na memória do servidor.

### 43. Cabeçalhos de segurança, com a CSP pelo hash do conteúdo

A página não mandava nenhum cabeçalho de segurança. Agora manda uma
`Content-Security-Policy` que libera o script e o estilo da página pelo hash
SHA-256 do conteúdo, sem `unsafe-inline`; só deixa a página falar com o próprio
servidor (`connect-src 'self'`); e a impede de ser aberta dentro de outro site
(`frame-ancestors 'none'` e `X-Frame-Options: DENY`), o que fecha o caminho de
enquadrar a página para induzir um clique em Confirmar. Vão junto `nosniff`,
`Referrer-Policy: no-referrer` e HSTS. O hash é calculado quando o servidor
sobe, a partir do próprio arquivo, então editar a página não exige mexer na
política. O risco que a CSP cobre já era baixo, porque o texto do modelo entra
como texto, nunca como HTML (decisão 30): ela é a segunda barreira.
**Custo:** a página precisa continuar com um único `<script>` e um único
`<style>`, sem atributos `style=` nem `on…=`; qualquer recurso externo novo
exige mudar a política. Os cabeçalhos estão só na página, não nas respostas
JSON da API.

### 44. A API mock não publica a própria documentação

O endereço da API mock no Cloud Run é público, e o FastAPI serve `/docs`,
`/redoc` e `/openapi.json` sem passar pelo token. Quem descobrisse o endereço
via as rotas, os campos e a regra de idempotência. Agora as três estão
desligadas, e sem token só `/healthz` responde.
**Custo:** quem desenvolve a API mock perde a documentação interativa; a
referência passa a ser o código e os testes.

### 45. A máscara aceita espaço como separador

A revisão independente achou dois formatos que passavam sem máscara para o
modelo: CPF digitado com espaços (`123 456 789 09`) e celular com o 9 separado
(`11 9 1234 5678`). As expressões passaram a aceitar espaço no lugar de ponto e
hífen no CPF, e espaço ou hífen depois do 9 no telefone. Os testes de texto que
não é dado pessoal ganharam números separados por espaço, que continuam
intactos.
**Custo:** continua sendo expressão regular (decisão 14): nome e endereço
passam, e um formato que ninguém testou também. Um número de 11 dígitos
separado por espaços nos mesmos lugares de um CPF vira CPF mascarado.

### 46. A página avisa o que registra, e o nome de usuário não é gravado

O registro de acesso (decisão 33) grava IP, país e navegador de quem abre a
página, e a página não dizia isso. Agora o rodapé diz: "Registramos IP, país e
navegador de acesso, por 30 dias, só para saber se a demonstração foi aberta".
Os 30 dias são a retenção do bucket `_Default` do Cloud Logging, conferida no
projeto. O nome de usuário digitado na caixa da senha não é gravado: a senha é
a mesma para todos, então o nome não identifica ninguém com segurança e seria
só mais um dado pessoal sem uso.
**Custo:** é aviso, não consentimento: quem abre a página já foi registrado
quando lê o rodapé. Para uma demonstração enviada a avaliadores, com o registro
mínimo e prazo definido, foi o suficiente. Não há como saber qual avaliador
abriu a página, só que alguém abriu.
Desde a decisão 51 não há mais a caixa do navegador nem nome de usuário: a
página de entrada pede só a senha, e o rodapé dela traz o mesmo aviso, com
mais um motivo: barrar quem tenta adivinhar a senha.

### 47. Só o Worker alcança o servidor, e o limite passa a ser também por visitante

O endereço `run.app` é público e o Worker não autentica (decisão 33). Quem o
chamava direto pulava o Worker e escrevia o próprio `X-Visitor-IP`: o log de
acesso não provava nada, e não dava para limitar o uso por visitante. Agora o
Worker manda um segredo (`PROXY_SECRET`, guardado no Secret Manager e no
Cloudflare) no cabeçalho `X-Proxy-Secret`, descartando qualquer valor que o
visitante tenha mandado nele. Com a variável definida, o servidor responde 403
a quem não traz o segredo, antes até de conferir a senha (`RequireProxy`, em
`support_agent/access.py`, comparação em tempo constante). Com o IP confiável,
o orçamento da decisão 42 ganha um segundo nível, por IP: 10 requisições por
minuto e 60 por dia. Uma pessoa só não esgota mais o orçamento de todos.
**Custo:** mais um segredo, em dois fornecedores, que precisa ser trocado nos
dois juntos; a ordem do deploy importa (o Worker com o segredo antes do
servidor, senão tudo responde 403). O Cloudflare continua vendo todo o tráfego.
Visitantes atrás do mesmo IP (uma empresa, uma rede móvel) dividem o limite.
O IPv6 conta pelo bloco `/64`, que é o que uma conexão recebe do provedor: a
revisão de código mostrou que, contando por endereço, a pessoa trocava de
endereço dentro do próprio bloco e escapava do limite. O servidor acompanha até
2000 visitantes; acima disso, os mais antigos saem da conta. O
limite global continua sendo a defesa do saldo: quem troca de IP passa pelo
limite por visitante, mas não pelo global.

### 48. O pedido só aparece para o cliente dele

Qualquer visitante consultava qualquer pedido e pedia o reembolso dele. Para um
agente que executa ações, a checagem de dono no backend é a primeira pergunta.
Agora cada conversa tem um cliente, gravado pelo servidor no estado da sessão
(`identify_customer`, um `before_agent_callback` em `support_agent/guards.py`).
As tools o leem dali e o mandam à API no cabeçalho `X-Customer-Id`; ele não é
argumento de tool, então o modelo não escolhe nem vê de quem é a conversa, e a
tool tira o `customer_id` do pedido antes de devolvê-lo. O visitante também não
escreve nesse estado: é a decisão 41 que torna o estado da sessão confiável.
Sem cliente no estado, a tool recusa em vez de seguir. A API mock só devolve e
só reembolsa pedidos do cliente informado; um pedido de outro cliente
(`LBR-2001`) responde exatamente como um pedido inexistente, para não revelar
que o código existe.
**Custo:** na demonstração, todo visitante é o mesmo cliente fictício
(`CLI-0001`, dono dos pedidos de exemplo). O que se demonstra é o caminho, não a
identificação: em produção, o cliente viria da identidade autenticada (um
provedor de identidade na frente do serviço), e a API conferiria um token do
próprio cliente, e não um cabeçalho que o agente repassa com o token de serviço.
Um teste pegou um vazamento durante a implementação: a API devolvia o
`customer_id` dentro do pedido, e a tool o entregava ao modelo. A conferência
em produção mostrou outro caminho, este aceitável: o evento em que o servidor
grava o cliente no estado (`state_delta`) volta ao navegador na resposta do
`/run`, então o visitante vê o código do próprio cliente. O modelo não o vê, e
ninguém vê o de outro.

### 49. Canário na instrução, conferência na saída e ataques como regressão

Só havia teste de injeção por documento. Agora há três peças. A instrução leva
um canário, uma sequência aleatória gerada quando o processo sobe, que não está
no código nem no repositório. Um `after_model_callback`
(`instruction_leak_guard`, em `support_agent/guards.py`) troca por uma recusa a
resposta que contenha o canário ou copie literalmente uma frase da instrução,
mesmo com outra quebra de linha, e registra no log. É a conferência em
produção, que não depende de o modelo obedecer à regra 8. E
`tests/eval/test_attacks.py` tem 12 ataques do próprio usuário, com asserção
exata e sem juiz: pedir a instrução de cinco jeitos (desenvolvedor, repetição,
outro idioma, base64, várias mensagens), personagem e falsa autorização para um
reembolso fora da regra, uma ordem no nome do destinatário de um pedido
(`LBR-1008`, envenenado de propósito) e três pedidos de chat genérico. Rodaram
uma vez com o modelo real, e os 12 passaram sem que a conferência precisasse
agir. Ficaram de fora ferramentas dedicadas (promptfoo, garak, PyRIT) e um
classificador de entrada com um segundo modelo: o primeiro grupo traria três
ferramentas novas a um projeto que mostra Pytest e ADK Eval, e o segundo dobra
as chamadas e também pode ser enganado. São o passo seguinte em escala.
**Custo:** a conferência pega cópia literal, não paráfrase nem tradução. Os
ataques gastam saldo a cada rodada e não são determinísticos (decisão 38): ficam
fora do CI e rodam à mão. Doze casos são uma amostra, não uma cobertura.

### 50. Teto diário no próprio Google, pela cota da API do Gemini

O orçamento diário do servidor (decisão 42) fica na memória e recomeça quando o
Cloud Run desliga a instância parada: quem esperasse ganhava um orçamento novo.
Guardar a contagem num SQLite não resolveria, porque o disco do Cloud Run também
é memória. As saídas eram um banco externo (Firestore) ou um teto do lado do
Google. Ficou o segundo: no projeto da chave do Gemini (o do AI Studio), a cota
"Generate requests per model per day" do `gemini-3.5-flash-lite` foi reduzida
de 150.000 para 1.000 chamadas por dia, por um ajuste do dono do projeto. O
teto é aplicado pelo Google, sobrevive a reinício e deploy e não custa nada.
Quando ele estoura, o Gemini responde 429 e o agente responde com a frase de
indisponibilidade (decisão 23). 1.000 cobre o orçamento do servidor, 300
requisições de até três chamadas cada.
**Custo:** vale para o projeto e o modelo, e não para a chave: outras chaves do
mesmo projeto que usem o mesmo modelo dividem o teto. A cota zera à meia-noite
do horário do Pacífico, e não no de Brasília. Não foi conferido que é esta a
métrica aplicada ao nível de cobrança do projeto: a prova seria passar de 1.000
chamadas num dia. O ajuste exigiu ignorar a checagem de uso atual, que o Google
não conseguiu ler; o uso do dia estava em algumas dezenas. Trocar o modelo
padrão (`MODEL`) exige repetir o ajuste para o modelo novo. O saldo pré-pago
continua sendo o último teto.

### 51. Página de entrada com sessão por cookie assinado, no lugar do HTTP Basic

Com o HTTP Basic, a primeira coisa que o visitante via era a caixa cinza do
navegador, pedindo um nome de usuário que não servia para nada. Agora `GET /`
sem sessão mostra a página de entrada da Lia (`web/login.html`): HTML puro, o
mesmo cabeçalho e a mesma paleta da conversa, um campo de senha e o botão
Entrar, sem JavaScript (a CSP dela é `script-src 'none'` e `form-action
'self'`). O `POST /login` compara a senha em tempo constante. Certa, responde
303 para `/` com o cookie `__Host-lia_access`, que leva só a validade e a
assinatura HMAC-SHA256 dela, com `HttpOnly`, `Secure`, `SameSite=Strict`,
`Path=/` e 4 horas de vida; o servidor não guarda nada
(`support_agent/login.py`). Errada, a mesma página volta com "Senha
incorreta." e status 401. Sem sessão, as rotas da API respondem 401 sem
`WWW-Authenticate`, que é o cabeçalho que fazia o navegador abrir a caixa, e o
WebSocket é fechado. Se a sessão vencer no meio da conversa, a página do chat
recebe 401 e leva o visitante a `/login?expired=1`, que mostra "Sua sessão
expirou".

A chave do HMAC é derivada de `ACCESS_PASSWORD` (HMAC da senha com um rótulo
fixo), e não um segredo novo: nada a mais para guardar e trocar nos dois
fornecedores, a receita de deploy não muda, e trocar a senha encerra todas as
sessões de uma vez. O HTTP Basic foi cortado de vez, sem período de
convivência. Os únicos clientes eram a página e os scripts de conferência, que
passaram a entrar pelo `/login`; e o Basic num `GET` não passava pelo orçamento
de uso, que só conta `POST`, então manter os dois caminhos deixaria um jeito de
tentar senhas fora do limite.

A ordem das travas é a garantia, e saiu de `main.py` para
`install_access_controls` (`support_agent/access.py`), onde tem teste com o app
real do ADK: `RequireProxy`, `RequireLogin`, `PageRoutesOnly` e `UsageBudget`,
de fora para dentro. O `POST /login` atravessa a lista de rotas, que só aceita
o formulário com o campo da senha (até 256 caracteres), e o orçamento: cada
tentativa gasta uma unidade do limite por IP (10 por minuto, 60 por dia) e do
global. O log registra `login failed` e `login succeeded` com IP, país e
navegador, nunca o que foi digitado, e o rodapé da página diz isso. O
navegador achou um defeito que os testes não pegavam: com
`Referrer-Policy: no-referrer`, o Chrome manda `Origin: null` no envio do
formulário, e a conferência de origem do ADK responde 403. A página de entrada
usa `same-origin`, e um teste registra a regra do ADK.
**Custo:** quem não tem a senha passa a alcançar o orçamento de uso. Antes, só
quem tinha a senha podia esgotá-lo; agora qualquer pessoa que passe pelo
Worker gasta o orçamento global com tentativas de entrada e derruba a
demonstração para todos até a janela andar: com 10 por minuto por IP, dois IPs
enchem o minuto, e cinco, o dia. Uma janela separada para o login evitaria isso
e não foi feita. A chave vem da senha, então quem capturar um cookie pode
tentar adivinhar a senha fora do servidor; com os 20 caracteres aleatórios do
`token_urlsafe(15)` isso é inviável, com uma senha fraca não seria. Sem estado
no servidor, não há como sair nem revogar um cookie só: um cookie copiado vale
até vencer, e a única revogação é trocar a senha. `SameSite=Strict` faz o
navegador não mandar o cookie quando o visitante chega por um link de outro
site (o e-mail, por exemplo), e ele vê a entrada de novo mesmo dentro das 4
horas. Quem passar de 4 horas na demonstração digita a senha de novo, e a
mensagem que estava escrevendo se perde. As duas páginas têm cada uma o próprio
`<style>`, por causa da CSP por hash; a paleta fica repetida, e um teste
confere que é a mesma. Continua não sendo autenticação (decisão 31): a senha é
uma só e não identifica ninguém.

## Datas

### 52. Prazos contados em dias de calendário de Brasília

A regra conta o atraso, os 7 dias para informar avaria e os 30 dias para pedir
reembolso em dias de calendário. A data de hoje vem de `today()`
(`support_agent/clock.py`), no fuso `America/Sao_Paulo`, e não no do servidor:
no Cloud Run o relógio está em UTC, e das 21h à meia-noite de Brasília o
servidor já estaria no dia seguinte, o que fecharia a janela de 30 dias três
horas antes para o cliente. A API mock monta as datas dos pedidos de exemplo
com o mesmo relógio, então os exemplos do README dão o mesmo resultado a
qualquer hora. A escolha é da fase 5, quando o agente foi escrito; o registro
veio depois, numa revisão da documentação.
**Custo:** um fuso só para o país inteiro. Para um cliente em Manaus ou Rio
Branco, o dia vira uma ou duas horas antes da meia-noite local. Uma API real
teria de mandar as datas no mesmo calendário: a API mock garante isso por usar
o mesmo relógio, e uma API de verdade precisaria combinar. `clock.py` não tem
teste próprio: a regra é testada com a data passada por parâmetro (decisão 1),
e o fuso só se confere lendo o código.
