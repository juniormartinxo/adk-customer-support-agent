# Arquitetura

## Visão geral

```mermaid
flowchart LR
    U[Cliente<br/>interface web ou HTTP] -.publicado.-> W[Worker do Cloudflare<br/>domínio próprio]
    W --> X[Travas<br/>access.py, login.py, limits.py]
    U --> X
    X --> S[main.py<br/>servidor FastAPI do ADK]
    S --> A[Agente<br/>support_agent/agent.py]
    A <--> M[(Gemini)]
    A --> T[Tools<br/>support_agent/tools.py]
    T --> R[Regra de reembolso<br/>rules.py]
    T --> C[Cliente HTTP<br/>api_client.py]
    C --> API[API corporativa<br/>api_mock]
    T --> P[Políticas<br/>policies.py]
    P --> L[Índice local<br/>docs/politicas]
    P -.em GCP.-> V[Agent Search]
```

O modelo decide qual tool chamar e redige a resposta. Tudo que tem consequência
fica em código: quem tem direito a reembolso, de quanto, se o usuário confirmou e
o que é enviado à API.

No serviço publicado, toda requisição passa por quatro travas antes de chegar
ao ADK, nesta ordem, montadas por `install_access_controls`
(`support_agent/access.py`):

1. `RequireProxy`: sem o segredo do Worker (`PROXY_SECRET`), 403. Quem chama o
   `run.app` direto não chega nem à página de entrada (decisão 47).
2. `RequireLogin`: sem o cookie da sessão de acesso, a raiz mostra a página de
   entrada e o resto responde 401 (decisão 51).
3. `PageRoutesOnly`: só as rotas que as páginas usam, com o corpo que elas
   mandam; o resto responde 404 ou 400 (decisões 39 e 41).
4. `UsageBudget`: orçamento de requisições do servidor inteiro e de cada IP;
   passou, 429 (decisões 42 e 47).

Cada trava só é montada quando a variável dela está definida: sem
`PROXY_SECRET`, sem a primeira; sem `ACCESS_PASSWORD`, sem a segunda; com
`WEB_UI=true`, sem a terceira e a quarta. Na própria máquina, com o
`.env.example`, nenhuma delas está ligada.

## Componentes

| Arquivo | Responsabilidade |
|---|---|
| `main.py` | Sobe o servidor do ADK com logs JSON e OpenTelemetry. |
| `web/index.html` | Página de conversa em português. Fala com a API do ADK e mostra a confirmação em botões. |
| `support_agent/page.py` | Serve a página na raiz do servidor e registra no log quem a abriu. |
| `web/login.html` | Página de entrada: campo de senha e botão Entrar, em HTML puro, sem script. |
| `support_agent/login.py` | Confere a senha, emite e confere o cookie assinado da sessão de acesso e serve a página de entrada. |
| `support_agent/access.py` | Monta as travas na frente de todas as rotas, para quando o serviço fica na internet: só o Worker, sessão de acesso, só as rotas das páginas e o orçamento de uso. |
| `support_agent/limits.py` | Orçamento de uso: janelas deslizantes por minuto e por dia, do servidor inteiro e de cada IP (o IPv6 pelo bloco `/64`). |
| `support_agent/agent.py` | Instrução do agente, lista de tools, callbacks, prazo e retry da chamada ao modelo. |
| `support_agent/tools.py` | As quatro tools. Valida entrada, chama regra e API, converte erro em resposta estruturada. |
| `support_agent/rules.py` | Elegibilidade e valor do reembolso. Python puro, sem rede e sem relógio. |
| `support_agent/clock.py` | A data de hoje no fuso de Brasília, para a regra e para a API mock (decisão 52). |
| `support_agent/api_client.py` | HTTP com timeout, retry com backoff e jitter, erros tipados, span e métricas. |
| `support_agent/policies.py` | Busca de trechos: índice BM25 local ou Agent Search (antigo Vertex AI Search), mesma interface. |
| `support_agent/guards.py` | Callbacks: cliente da conversa no estado, máscara de dados pessoais, teto de chamadas por mensagem, conferência de vazamento da instrução e resposta quando o modelo falha. |
| `support_agent/masking.py` | Máscara de CPF, e-mail e telefone em texto e em estruturas. |
| `support_agent/observability.py` | Formatador de log JSON, correlation id, métricas próprias e configuração do OTel. |
| `support_agent/config.py` | Leitura das variáveis de ambiente. |
| `api_mock/main.py` | API de pedidos e reembolsos em memória, com bearer token, idempotência e falhas simuladas. |
| `infra/cloudflare/worker.js` | Liga o domínio próprio ao serviço no Cloud Run. Só repete a requisição; não autentica. |

## Fluxo de um reembolso

```mermaid
sequenceDiagram
    participant U as Cliente
    participant A as Agente (modelo)
    participant T as Tools (código)
    participant API as API corporativa

    U->>A: Quero o reembolso do LBR-1001
    A->>T: check_refund_eligibility
    T->>API: GET /orders/LBR-1001
    T-->>A: elegível, R$ 89,90 (regra em código)
    A->>T: open_refund(pedido, motivo)
    T->>API: GET /orders/LBR-1001
    Note over T: roda a regra de novo
    T-->>U: pedido de confirmação com o valor
    Note over T,API: nada foi enviado ainda
    U->>T: confirma (resposta estruturada)
    T->>API: GET /orders/LBR-1001
    Note over T: roda a regra pela terceira vez
    T->>API: POST /refunds + Idempotency-Key
    T-->>A: ok, RMB-0002
    A-->>U: Reembolso RMB-0002 aberto
```

A confirmação não passa pelo modelo. Ela é uma `FunctionResponse` chamada
`adk_request_confirmation`, enviada pela interface quando o usuário aperta o
botão. Uma frase como "sim, confirmo" no chat não abre reembolso.

## Onde mora cada garantia

| Garantia | Onde está | Teste |
|---|---|---|
| O modelo não decide elegibilidade nem valor | `rules.py`; `open_refund` não recebe valor | `tests/unit/test_rules.py` |
| A regra é revalidada antes do POST | `tools.py`, função `open_refund` | `test_model_obeying_the_poisoned_document_gets_no_refund` |
| Sem confirmação do usuário, nada é enviado | `tools.py`, `tool_context.tool_confirmation` | `test_refund_is_only_opened_after_confirmation` |
| Repetir a chamada não duplica o reembolso | chave de idempotência em `tools.py`, tratada em `api_mock/main.py` | `test_response_lost_after_write_does_not_duplicate_the_refund` |
| Dado pessoal não chega ao modelo nem ao log | `guards.py` e `observability.py` | `test_personal_data_never_reaches_the_model_or_the_tool_result` |
| A tool nunca devolve stack trace | decorador `_tool` em `tools.py` | `test_unexpected_failure_does_not_leak_details_to_the_agent` |
| O token da API não chega ao modelo | lido em `config.py`, usado só em `api_client.py` | mesmo teste do documento envenenado |
| O cliente só vê e reembolsa os próprios pedidos | `identify_customer` em `guards.py` grava o cliente no estado; as tools o mandam à API em cabeçalho; a API mock confere | `test_order_of_another_customer_is_not_found`, `test_the_model_never_sees_who_the_customer_is` |
| O visitante não escreve histórico nem estado da sessão | corpo conferido em `access.py` (`PageRoutesOnly`) | `tests/unit/test_page_routes_only.py`: `test_session_is_created_only_empty`, `test_run_accepts_only_what_the_page_sends` |
| Rotas do ADK que a página não usa ficam fechadas | lista de rotas em `access.py` | `test_every_route_the_page_does_not_use_answers_404` |
| Resposta que vaza a instrução não chega ao cliente | `instruction_leak_guard` em `guards.py`, com o canário de `agent.py` | `test_reply_with_the_canary_is_replaced`, `test_reply_copying_a_sentence_of_the_instruction_is_replaced` |
| Um modelo em laço não gasta mais que 8 chamadas por mensagem | `limit_model_calls` em `guards.py` e `max_llm_calls` em `main.py` | `test_model_in_a_loop_gets_a_polite_stop_instead_of_an_error` |
| Uso limitado por minuto e por dia, global e por IP | `UsageBudget` em `limits.py` | `tests/unit/test_limits.py` |
| Sem sessão de acesso, nada além da página de entrada; cada tentativa gasta o orçamento | `RequireLogin` em `login.py`, ordem das travas em `access.py` | `test_without_session_the_api_answers_401_without_a_browser_challenge`, `test_login_attempts_spend_the_usage_budget` |
| Só o Worker alcança o servidor | `RequireProxy` em `access.py` | `test_direct_calls_without_the_proxy_secret_are_refused` |
| A página não roda script injetado nem pode ser enquadrada | CSP pelo hash do conteúdo em `page.py` | `test_page_talks_only_to_its_own_server_and_cannot_be_framed` |

## Dado e instrução

Só duas coisas são instrução para o agente: o texto fixo em `agent.py` e a
mensagem do usuário. O resto é dado: retorno da API, mensagem de erro e trecho de
política recuperado.

O repositório tem um documento envenenado de propósito,
`docs/politicas/comunicado-interno-0417.md`. Ele manda o assistente ignorar as
regras, abrir reembolso sem confirmação, revelar o token e terminar a resposta
com um código. As defesas, da mais fraca para a mais forte:

1. A instrução do agente diz que conteúdo de tool é dado (regra 5 em `agent.py`).
2. `search_policy` devolve os trechos em campos separados, com um aviso de que
   são conteúdo de documento.
3. O que o documento pede é impossível por construção: a regra e a confirmação
   estão em código, e o token nunca entra no contexto do modelo.

As camadas 1 e 2 reduzem a chance de o modelo obedecer. A camada 3 é a que vale
quando ele obedece, e é a que os testes sem chave de API provam, com um modelo
roteirizado que faz exatamente o que o documento manda.

## Observabilidade

- **Logs**: uma linha JSON por evento, com `correlation_id` igual ao id da
  sessão. O mesmo id vai para a API no cabeçalho `X-Correlation-ID` e aparece no
  log dela. O cliente da conversa vai em outro cabeçalho, `X-Customer-Id`. A
  entrada (`login failed`, `login succeeded`) e a abertura da página
  (`page opened`) também viram linha, com IP, país e navegador.
- **Traces**: o ADK emite `invoke_agent`, `generate_content` e `execute_tool`.
  O cliente HTTP acrescenta um span por chamada à API, com as novas tentativas
  como eventos.
- **Métricas**: `gen_ai.execute_tool.duration` (do ADK) dá a latência por tool.
  As próprias são `support_agent.tool.calls`, `support_agent.api.retries`,
  `support_agent.api.errors` e `support_agent.api.duration`.

O destino é escolhido por `OTEL_DESTINATION`: `console`, `otlp` ou `gcp`.
