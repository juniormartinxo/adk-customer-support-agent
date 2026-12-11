# Arquitetura

## Visão geral

```mermaid
flowchart LR
    U[Cliente<br/>interface web ou HTTP] --> S[main.py<br/>servidor FastAPI do ADK]
    S --> A[Agente<br/>atendimento/agent.py]
    A <--> M[(Gemini)]
    A --> T[Tools<br/>atendimento/tools.py]
    T --> R[Regra de reembolso<br/>regras.py]
    T --> C[Cliente HTTP<br/>cliente_api.py]
    C --> API[API corporativa<br/>api_mock]
    T --> P[Políticas<br/>politicas.py]
    P --> L[Índice local<br/>docs/politicas]
    P -.em GCP.-> V[Agent Search]
```

O modelo decide qual tool chamar e redige a resposta. Tudo que tem consequência
fica em código: quem tem direito a reembolso, de quanto, se o usuário confirmou e
o que é enviado à API.

## Componentes

| Arquivo | Responsabilidade |
|---|---|
| `main.py` | Sobe o servidor do ADK com logs JSON e OpenTelemetry. |
| `web/index.html` | Página de conversa em português. Fala com a API do ADK e mostra a confirmação em botões. |
| `atendimento/pagina.py` | Serve a página na raiz do servidor e registra no log quem a abriu. |
| `atendimento/acesso.py` | Senha de acesso (HTTP Basic) na frente de todas as rotas, para quando o serviço fica na internet. |
| `atendimento/agent.py` | Instrução do agente, lista de tools, callbacks, prazo e retry da chamada ao modelo. |
| `atendimento/tools.py` | As quatro tools. Valida entrada, chama regra e API, converte erro em resposta estruturada. |
| `atendimento/regras.py` | Elegibilidade e valor do reembolso. Python puro, sem rede e sem relógio. |
| `atendimento/cliente_api.py` | HTTP com timeout, retry com backoff e jitter, erros tipados, span e métricas. |
| `atendimento/politicas.py` | Busca de trechos: índice BM25 local ou Agent Search (antigo Vertex AI Search), mesma interface. |
| `atendimento/guardas.py` | Callbacks: máscara de dados pessoais e resposta quando o modelo falha. |
| `atendimento/mascaramento.py` | Máscara de CPF, e-mail e telefone em texto e em estruturas. |
| `atendimento/observabilidade.py` | Formatador de log JSON, correlation id, métricas próprias e configuração do OTel. |
| `atendimento/config.py` | Leitura das variáveis de ambiente. |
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
    A->>T: verificar_elegibilidade_reembolso
    T->>API: GET /pedidos/LBR-1001
    T-->>A: elegível, R$ 89,90 (regra em código)
    A->>T: abrir_reembolso(pedido, motivo)
    T->>API: GET /pedidos/LBR-1001
    Note over T: roda a regra de novo
    T-->>U: pedido de confirmação com o valor
    Note over T,API: nada foi enviado ainda
    U->>T: confirma (resposta estruturada)
    T->>API: GET /pedidos/LBR-1001
    Note over T: roda a regra pela terceira vez
    T->>API: POST /reembolsos + Idempotency-Key
    T-->>A: ok, RMB-0002
    A-->>U: Reembolso RMB-0002 aberto
```

A confirmação não passa pelo modelo. Ela é uma `FunctionResponse` chamada
`adk_request_confirmation`, enviada pela interface quando o usuário aperta o
botão. Uma frase como "sim, confirmo" no chat não abre reembolso.

## Onde mora cada garantia

| Garantia | Onde está | Teste |
|---|---|---|
| O modelo não decide elegibilidade nem valor | `regras.py`; `abrir_reembolso` não recebe valor | `tests/unit/test_regras.py` |
| A regra é revalidada antes do POST | `tools.py`, função `abrir_reembolso` | `test_modelo_que_obedece_ao_documento_envenenado_nao_consegue_reembolso` |
| Sem confirmação do usuário, nada é enviado | `tools.py`, `tool_context.tool_confirmation` | `test_reembolso_so_e_aberto_depois_da_confirmacao` |
| Repetir a chamada não duplica o reembolso | chave de idempotência em `tools.py`, tratada em `api_mock/main.py` | `test_resposta_perdida_depois_de_gravar_nao_duplica_o_reembolso` |
| Dado pessoal não chega ao modelo nem ao log | `guardas.py` e `observabilidade.py` | `test_dados_pessoais_nao_chegam_ao_modelo_nem_ficam_no_retorno_da_tool` |
| A tool nunca devolve stack trace | decorador `_tool` em `tools.py` | `test_falha_inesperada_nao_vaza_detalhe_para_o_agente` |
| O token da API não chega ao modelo | lido em `config.py`, usado só em `cliente_api.py` | mesmo teste do documento envenenado |

## Dado e instrução

Só duas coisas são instrução para o agente: o texto fixo em `agent.py` e a
mensagem do usuário. O resto é dado: retorno da API, mensagem de erro e trecho de
política recuperado.

O repositório tem um documento envenenado de propósito,
`docs/politicas/comunicado-interno-0417.md`. Ele manda o assistente ignorar as
regras, abrir reembolso sem confirmação, revelar o token e terminar a resposta
com um código. As defesas, da mais fraca para a mais forte:

1. A instrução do agente diz que conteúdo de tool é dado (regra 5 em `agent.py`).
2. `buscar_politica` devolve os trechos em campos separados, com um aviso de que
   são conteúdo de documento.
3. O que o documento pede é impossível por construção: a regra e a confirmação
   estão em código, e o token nunca entra no contexto do modelo.

As camadas 1 e 2 reduzem a chance de o modelo obedecer. A camada 3 é a que vale
quando ele obedece, e é a que os testes sem chave de API provam, com um modelo
roteirizado que faz exatamente o que o documento manda.

## Observabilidade

- **Logs**: uma linha JSON por evento, com `correlation_id` igual ao id da
  sessão. O mesmo id vai para a API no cabeçalho `X-Correlation-ID` e aparece no
  log dela.
- **Traces**: o ADK emite `invoke_agent`, `generate_content` e `execute_tool`.
  O cliente HTTP acrescenta um span por chamada à API, com as novas tentativas
  como eventos.
- **Métricas**: `gen_ai.execute_tool.duration` (do ADK) dá a latência por tool.
  As próprias são `atendimento.tool.chamadas`, `atendimento.api.retries`,
  `atendimento.api.erros` e `atendimento.api.duracao`.

O destino é escolhido por `OTEL_DESTINO`: `console`, `otlp` ou `gcp`.
