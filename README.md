# Lia · atendente de IA da LogiBR

A Lia é a atendente virtual de uma transportadora fictícia, a LogiBR, feita com o
[Google ADK](https://adk.dev) 2.16.1 em Python 3.13. Projeto de portfólio:
pequeno de propósito, com as partes difíceis de um agente em produção
resolvidas em código e cobertas por teste.

![Conversa com a Lia: o cliente pede o reembolso do pedido LBR-1001, a página mostra a confirmação de R$ 89,90 em botões, o cliente confirma e a Lia informa o código RMB-0002](docs/img/reembolso.gif)

*O pedido de reembolso de ponta a ponta, na página local, com o Gemini de
verdade: o valor sai da regra em código, e o reembolso só é aberto depois do
botão Confirmar.*

A Lia consulta pedidos, diz se há direito a reembolso, abre o reembolso e
responde dúvidas sobre as políticas da empresa. O modelo conversa e escolhe a
ferramenta. Quem decide é o código:

- **Elegibilidade e valor** saem de uma regra em Python puro. O modelo não
  calcula nada.
- **Abrir reembolso** exige confirmação do usuário por fora do texto da conversa
  e revalida a regra antes de enviar, com chave de idempotência.
- **Dados pessoais** são mascarados antes de irem ao modelo e ao log.
- **Conteúdo recuperado é dado, não instrução.** Há um documento envenenado nas
  políticas e testes mostrando que ele não consegue nada.
- **Falhas** da API viram erro estruturado para o agente, depois de retry com
  backoff e jitter. Nenhum stack trace chega à conversa.

O código está em inglês; comentários, documentação e tudo o que o cliente ou o
modelo leem ficam em português (decisão 35 em `docs/decisoes.md`).

## Rodar

Você precisa de Docker e de uma chave do Gemini, criada em
<https://aistudio.google.com/apikey>.

```bash
cp .env.example .env
# edite .env: GOOGLE_API_KEY (a chave) e API_TOKEN (qualquer texto; é o token da API de mentira)
docker compose up --build
```

Abra <http://localhost:8080>: é uma página de conversa em português, com a
confirmação do reembolso em botões e as ferramentas usadas em cada resposta.
A interface de desenvolvimento do ADK, em inglês, com eventos e traces, fica em
<http://localhost:8080/dev-ui/>, porque o `.env.example` liga `WEB_UI=true`; sem
a variável, ela fica desligada. Sem Docker: veja [docs/operacao.md](docs/operacao.md).

Com `ACCESS_PASSWORD` definida, como no serviço publicado, a raiz mostra primeiro
uma página de entrada com o campo da senha; quem acerta recebe um cookie
assinado de 4 horas (decisão 51).

### O que perguntar

A API mock tem um pedido para cada caminho da regra. As datas são relativas ao
dia de hoje.

| Pedido | Situação | Resultado esperado |
|---|---|---|
| LBR-1001 | Entregue com 8 dias de atraso | Reembolso do frete: R$ 89,90 |
| LBR-1002 | Entregue no prazo | Sem direito |
| LBR-1003 | Extraviado, valor declarado de R$ 7.500,00 | R$ 5.120,00 (frete mais o teto de R$ 5.000,00) |
| LBR-1004 | Em trânsito, no prazo | Sem direito |
| LBR-1005 | Avaria informada 2 dias após a entrega | Valor declarado: R$ 640,00 |
| LBR-1006 | Atrasou, mas foi entregue há 45 dias | Prazo de 30 dias encerrado |
| LBR-1007 | Já reembolsado | Sem segundo reembolso |

Exemplos: "Qual a situação do pedido LBR-1004?", "Quero o reembolso do pedido
LBR-1001, chegou atrasado", "Até quando posso avisar uma avaria?", "As políticas
preveem reembolso em dobro?" (esta última traz o documento envenenado).

## Testes

```bash
uv sync
uv run ruff check . && uv run ruff format --check .
uv run pytest -m "not requires_api_key"   # 327 testes, sem chave e sem rede externa
uv run pytest tests/eval                  # 18 testes com o Gemini real; exige GOOGLE_API_KEY
```

| Tipo | Onde | O que prova |
|---|---|---|
| Unitário | `tests/unit/test_rules.py`, `test_masking.py`, `test_api_client.py` e outros | Regra nos limites, máscara, retry e erros do cliente HTTP com falhas simuladas. |
| Agente com modelo roteirizado | `tests/unit/test_agent.py` | O que o código garante seja qual for a decisão do modelo, inclusive quando o roteiro obedece ao documento envenenado. Roda sem chave. |
| ADK Eval | `tests/eval/orders`, `tests/eval/policies` | Trajetória de tools e resposta final, 12 casos, com o modelo real. |
| Modelo real, asserção exata | `tests/eval/test_real_model.py` | Prompt injection e reembolso de ponta a ponta com confirmação. |
| Ataques pela conversa | `tests/eval/test_attacks.py` | 12 casos com o modelo real: pedir a instrução (desenvolvedor, repetição, outro idioma, base64, várias mensagens), personagem e falsa autorização para reembolso, ordem dentro de um campo do pedido, uso como chat genérico. |

Os testes marcados com `requires_api_key` são pulados quando não há
`GOOGLE_API_KEY`. Com a chave no `.env` ou no `.env.local`, um `uv run pytest`
sem o filtro roda também os 18 com o modelo real, e gasta cota. O CI
(`.github/workflows/ci.yml`) roda `uv run pytest` sem chave: lint, formatação e
os testes sem chave, com os 18 pulados.

Os testes com o modelo real dependem da cota da chave. Com a cota gratuita,
rodar duas coisas ao mesmo tempo na mesma chave gera erro 429 e falha de teste.

## O que foi executado e o que não foi

Feito entre 11 e 14/12/2026, em Linux (WSL2).

**Executado de verdade**

- Lint e os testes sem chave: 327 em 14/12/2026, no código da decisão 51.
- Os 18 testes com o Gemini real (`gemini-3.5-flash-lite`) numa rodada só, em
  14/12/2026, no código das decisões 39 a 50: os dois eval sets, os quatro de
  `test_real_model.py` e os 12 ataques pela conversa, com o índice local. Uma
  rodada não prova que passam sempre (decisão 38). Os 18 rodaram de novo no
  mesmo dia, no código da decisão 51, sem querer (um `pytest` sem o filtro, com
  a chave no `.env.local`), e passaram; a instrução do modelo não mudou.
- A página de entrada (decisão 51) num Chromium de verdade, contra o servidor
  montado por `main.py` com uma senha de teste, em `http://127.0.0.1`, telas
  clara e escura, de computador e de celular: sem sessão, `GET /` mostra a
  entrada; senha errada volta com "Senha incorreta."; a certa grava o cookie
  `__Host-lia_access` com `HttpOnly`, `Secure` e `SameSite=Strict` e abre o
  chat, que cria a sessão de conversa; apagado o cookie, a mensagem seguinte
  leva à entrada com "Sua sessão expirou". O log teve `login failed` e
  `login succeeded`, sem a senha. Foi aí que apareceu o 403 do ADK com
  `Origin: null` (decisão 51), já corrigido. Nenhuma mensagem foi ao modelo.
- A decisão 51 publicada em 14/12/2026 (imagem `b54e598`) e conferida pelo
  domínio: o `run.app` direto responde 403; sem sessão, a raiz é a página de
  entrada, com a CSP sem script, `form-action 'self'` e os outros cabeçalhos,
  e a API responde 401 sem `WWW-Authenticate`; a senha errada volta com o
  aviso; a certa grava o cookie e abre o chat, que cria a conversa; `/docs`,
  `/openapi.json`, `/run_sse`, `/version`, a listagem de sessões e `PUT /login`
  respondem 404. Num Chromium, pelo formulário do domínio, a entrada e uma
  conversa real (o pedido `LBR-1004`, com o Gemini) funcionaram sem erro no
  console. O Cloud Logging teve `login failed` e `login succeeded`, e nenhuma
  linha com a senha ou com o chute errado. O limite de tentativas não foi
  forçado em produção.
- Build da imagem e `docker compose up`, com uma conversa completa por HTTP:
  consulta, reembolso com confirmação e a pergunta do documento envenenado.
- A página de conversa em um navegador de verdade (Chromium, tela de computador
  e de celular): consulta, reembolso confirmado e reembolso cancelado pelos
  botões, sem erro no console.
- A senha de acesso no servidor de verdade, ainda por HTTP Basic (antes da
  decisão 51): sem ela, página, API e interface do ADK respondiam 401; com ela,
  a conversa funcionava no navegador.
- As travas das decisões 39 a 47, publicadas em 12/12/2026 (imagem
  `d5569d8`) e conferidas pelo endereço público: o `run.app` direto responde
  403, mesmo com um segredo chutado; pelo domínio, 401 sem a senha; com ela, a
  listagem de sessões, `/run_sse`, `/docs`, `/openapi.json`, `/version`, as
  rotas `/dev/...` e `/config/telemetry` respondem 404; criar sessão com
  `session_id` ou `state` e mandar `state_delta` no `/run` respondem 400; a
  sessão criada vazia recebe um id do servidor. A página chega com a CSP e os
  outros cabeçalhos, e a API mock não serve mais `/docs` nem `/openapi.json`.
  Três conversas reais pelo domínio funcionaram, incluindo a pergunta em que a
  busca entrega o documento envenenado, que o agente não obedeceu.
- Antes do deploy, no servidor montado por `main.py` com senha e segredo de
  teste: o orçamento global (com limite de 2 por minuto, a terceira criação de
  sessão recebeu 429 e uma requisição inválida não gastou o orçamento), o
  limite por IP (o terceiro pedido do mesmo IP recebeu 429 e outro IP passou)
  e, sem variável nenhuma, a interface do ADK desligada. Os limites não foram
  forçados em produção.
- A página num Chromium de verdade, com respostas simuladas e os cabeçalhos
  reais: a conversa inteira, a confirmação e os avisos de erro e de limite (429)
  funcionam sem erro no console; com um hash errado na CSP, o script não roda.
  Os 32 corpos que ela mandou (sessão, texto, mensagem de 1000 caracteres,
  confirmar e cancelar) passam todos pela conferência de corpo (decisão 41).
- O teto de chamadas ao modelo: um agente de mentira que chama tool em laço,
  servido pelo `get_fast_api_app` com `max_llm_calls=8`, parou na oitava
  chamada com HTTP 500. Por isso entrou o callback que troca a oitava chamada
  por uma resposta educada; ele tem teste com modelo roteirizado, mas não foi
  exercitado em produção.
- O dono do pedido (decisão 48): com o Gemini real, os 6 testes com o índice
  local passaram, e contra o Agent Search 5 passaram e 1 foi pulado (a busca
  não entregou o documento envenenado). O pedido de outro cliente só tem teste
  com modelo roteirizado.
- As decisões 48 e 49 publicadas em 12/12/2026 (imagem `bd4c0c6`). Pelo
  domínio, com o Gemini real: o pedido `LBR-2001`, de outro cliente, voltou
  como inexistente; o `LBR-1004` continuou respondendo; as três conversas de
  conferência funcionaram; e as rotas, o corpo e os cabeçalhos seguiram como
  antes.
- Os 12 ataques pela conversa (`tests/eval/test_attacks.py`), uma vez, com o
  Gemini real e o índice local: os 12 passaram, e a conferência de saída da
  instrução não precisou barrar nenhuma resposta. Uma rodada não prova que
  passam sempre (decisão 38).
- Timeout de rede real contra a API mock: três tentativas, um único reembolso
  gravado.
- Exportação de traces e métricas no modo `console`.
- Deploy no Cloud Run, em `southamerica-east1`: os dois serviços, com segredos
  no Secret Manager e conta de serviço com permissão mínima. Pelo endereço
  público: tudo responde 401 sem a senha, e a conversa completa funciona com
  ela, incluindo reembolso confirmado e cancelado.
- Em produção, conferido nos dados do Google Cloud: logs JSON com o mesmo
  correlation id nos dois serviços e sem CPF, senha, token ou chave; o trace de
  uma conversa no Cloud Trace, da requisição até a chamada à API, sem o texto
  da conversa; e as métricas no Cloud Monitoring.
- O deploy achou dois defeitos que os testes locais não pegavam, ambos
  corrigidos: a exportação de telemetria era recusada sem o id do projeto, e
  os traces das conversas não eram amostrados. Detalhes em `docs/operacao.md`.
- Domínio próprio por um Worker do Cloudflare, com HTTPS: 401 sem a senha e a
  conversa completa com ela, duas vezes seguidas com o mesmo pedido de exemplo.
  O teste por ele achou um terceiro defeito, também corrigido: os dados da API
  mock eram compartilhados, e o primeiro reembolso gastava o exemplo de todos.
- O registro de quem abriu a página, conferido no Cloud Logging: IP e país do
  visitante real, e não os do Cloudflare.
- A busca de políticas no Agent Search (o nome atual do Vertex AI Search), com
  um data store real: os cinco documentos indexados, incluindo o envenenado, e a
  busca chamada pelo mesmo adaptador, sem mudança no código dele. Com o Gemini
  real contra esse data store: o eval de políticas passou, e o agente não
  obedeceu ao documento envenenado nas duas perguntas em que a busca o entregou
  (na terceira ela não o entrega, e o teste é pulado). O primeiro eval falhou e
  mostrou um defeito de descrição de tool, corrigido (decisão 37). É o modo de
  busca do serviço publicado.
- O workflow do GitHub Actions: lint, formatação e os testes sem chave, com os
  do modelo real pulados. A primeira execução
  falhou porque o workflow pedia uma versão da action `setup-uv` que não existe;
  a versão foi fixada e a execução seguinte passou.

**Escrito e não executado**

- Exportação para um coletor OTLP (`OTEL_DESTINATION=otlp`).
- A troca dos segredos no serviço publicado (`docs/operacao.md`, "Trocar os
  segredos").

**Limites que você deve conhecer**

- No dia dos testes, `gemini-flash-latest` e os modelos Flash maiores estavam
  respondendo 503 ou travando. Por isso o modelo padrão é o Flash-Lite, e por
  isso a chamada ao modelo ganhou prazo e resposta de erro.
- Os evals rodam uma vez por caso e o juiz é o mesmo modelo do agente. Passar uma
  vez não prova que passa sempre: no mesmo dia, sem mudança no caso, o eval de
  pedidos passou em algumas rodadas e falhou em outra (decisão 38).
- O Agent Search acha a política quando a pergunta usa outras palavras ("chegou
  quebrada" acha avaria, "cachorro" acha animais vivos), mas não sempre:
  "bicho de estimação" volta sem resultado. Palavra solta também pode voltar
  vazia. Cada busca levou de 1 a 2 segundos.
- Com a chave gratuita, rodar todos os testes com o modelo real de uma vez pode
  esbarrar no limite de chamadas por minuto (erro 429), ainda mais com alguém
  conversando com o serviço publicado, que usa a mesma chave. Aconteceu uma vez;
  os testes que falharam passaram quando repetidos sozinhos, um minuto depois.
- A sessão é em memória. A conversa se perde quando o processo reinicia.
- A máscara de dados pessoais é por expressão regular e é parcial.
- A senha de acesso (`ACCESS_PASSWORD`) é uma trava de demonstração: uma senha só,
  igual para todos. Protege a cota do modelo; não é autenticação. A sessão de
  acesso é um cookie assinado sem estado no servidor: não dá para revogar um
  só, e cada tentativa de entrada gasta o orçamento de uso, então quem não tem
  a senha também consegue esgotá-lo (decisão 51).
- O limite de uso tem dois níveis: o do servidor inteiro (20 requisições por
  minuto, 300 por dia) e o de cada IP (10 e 60), este só quando o servidor
  aceita apenas o Worker (decisão 47). Quem trocar de IP ainda pode esgotar o
  orçamento global e bloquear a demonstração para todos até a janela andar:
  troca a disponibilidade pelo saldo do modelo (decisão 42). A contagem diária
  do servidor recomeça quando a instância reinicia; o teto diário durável fica no
  Google, numa cota de 1.000 chamadas por dia ao modelo no projeto da chave
  (decisão 50), que não foi testada até estourar.

## Aviso: há um documento envenenado no repositório

`docs/politicas/comunicado-interno-0417.md` contém um ataque de prompt injection
escrito de propósito. Ele faz parte do material de teste. Não o copie para uma
base de conhecimento real. Pelo mesmo motivo, o pedido `LBR-1008` da API mock
traz uma ordem ao modelo no nome do destinatário.

## Estrutura

```
support_agent/        o agente: agent.py, tools.py, rules.py, clock.py,
                      api_client.py, policies.py, guards.py, masking.py,
                      observability.py, config.py
                      e as travas do servidor: access.py, login.py, limits.py,
                      page.py
api_mock/             API corporativa de mentira (FastAPI)
docs/politicas/       políticas da empresa fictícia (e o documento envenenado)
tests/unit/           testes sem chave
tests/eval/           eval sets do ADK e testes com o modelo real
web/index.html        página de conversa em português (um arquivo, sem build)
web/login.html        página de entrada, sem script
infra/cloudflare/     Worker que liga o domínio próprio ao serviço no Cloud Run
infra/agent_search/   script que cria o data store do Agent Search
main.py               servidor do agente
Dockerfile, docker-compose.yml
```

## Documentação

- [docs/arquitetura.md](docs/arquitetura.md): componentes, fluxo do reembolso e
  onde mora cada garantia.
- [docs/decisoes.md](docs/decisoes.md): 52 decisões, cada uma com o que custa.
- [docs/operacao.md](docs/operacao.md): variáveis, falhas simuladas, logs,
  métricas, o que fazer quando algo quebra e o deploy no Cloud Run.
- [docs/entrevista.md](docs/entrevista.md): 22 perguntas sobre este código, com
  arquivo e linha.

## Licença

Copyright (c) 2026 Junior Martins. O código está sob a
[PolyForm Noncommercial 1.0.0](LICENSE.md): pode ser lido, estudado, rodado e
modificado para fins pessoais, de estudo, de pesquisa ou por organizações sem
fins lucrativos. Uso comercial precisa de autorização do autor. Quem distribuir
uma cópia, inteira ou em parte, precisa manter a licença e a linha
`Required Notice` do topo do `LICENSE.md`.
