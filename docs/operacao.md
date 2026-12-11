# Operação

## Subir o serviço

### Com Docker (agente e API mock)

```bash
cp .env.example .env     # preencha GOOGLE_API_KEY e API_TOKEN
docker compose up --build
```

A página de conversa, em português, fica em <http://localhost:8080>. A
interface de desenvolvimento do ADK, em inglês, fica em
<http://localhost:8080/dev-ui/>. O compose lê `.env` e `.env.local`
(o segundo vence). A porta só é aberta na própria máquina.

### Sem Docker

```bash
uv sync
uv run python -m api_mock     # terminal 1, porta 8001
uv run python main.py         # terminal 2, porta 8080
```

## Variáveis de ambiente

| Variável | Padrão | Para que serve |
|---|---|---|
| `GOOGLE_API_KEY` | sem padrão | Chave do Gemini (AI Studio). Segredo. |
| `API_TOKEN` | sem padrão | Bearer token da API corporativa. Segredo. |
| `MODELO` | `gemini-3.5-flash-lite` | Modelo do agente. |
| `MODELO_TIMEOUT_S` | `30` | Prazo de cada chamada ao modelo (mínimo 10). |
| `API_BASE_URL` | `http://localhost:8001` | Endereço da API corporativa. |
| `API_TIMEOUT_S` | `5` | Timeout de cada etapa da chamada HTTP. |
| `API_MAX_TENTATIVAS` | `3` | Total de tentativas por chamada à API. |
| `POLITICAS_BACKEND` | `local` | `local` ou `vertex`. |
| `VERTEX_SEARCH_DATASTORE` | sem padrão | Data store, quando o backend é `vertex`. |
| `LOG_LEVEL` | `INFO` | Nível do log. |
| `OTEL_DESTINO` | `nenhum` | `console`, `otlp`, `gcp` ou `nenhum`. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | sem padrão | Coletor, quando o destino é `otlp`. |
| `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT` | `NO_CONTENT` | Mantém prompt e resposta fora dos spans. |
| `ACESSO_SENHA` | vazia | Senha pedida pelo navegador em todas as rotas. Vazia: sem senha. Segredo. |
| `INTERFACE_WEB` | `true` | `false` desliga a interface do ADK (`/dev-ui/`). A página em português continua. |
| `HOST`, `PORT` | `127.0.0.1`, `8080` | Onde o servidor escuta. |

## Simular falhas da API

As taxas são frações de 0 a 1, lidas a cada requisição pela API mock.

| Variável | Efeito |
|---|---|
| `MOCK_TAXA_5XX=0.5` | Metade das requisições responde 503, sem processar. |
| `MOCK_TAXA_429=0.3` | 30% respondem 429 com `Retry-After: 1`. |
| `MOCK_TAXA_TIMEOUT=0.2` | 20% são processadas e a resposta é segurada. |
| `MOCK_ATRASO_TIMEOUT_S=10` | Quanto tempo a resposta é segurada. |

No compose, defina a variável no `.env` e recrie o serviço:
`docker compose up -d --force-recreate api-mock`.

## O que olhar

### Logs

Uma linha JSON por evento, na saída padrão dos dois serviços.

| Campo | Conteúdo |
|---|---|
| `timestamp`, `severity`, `logger`, `message` | O básico. |
| `correlation_id` | Id da sessão. É o mesmo no agente e na API. |
| `trace_id`, `span_id` | Presentes quando há um span ativo. |
| demais campos | O que foi passado em `extra=`, já mascarado. |

Mensagens que importam:

| Mensagem | Serviço | Significado |
|---|---|---|
| `tool executada` | agente | Uma tool terminou; `resultado` é `ok` ou o código do erro. |
| `falha transitória na API, nova tentativa` | agente | O cliente HTTP vai tentar de novo. |
| `chamada ao modelo falhou` | agente | Timeout, 503 ou cota do Gemini. |
| `falha inesperada na tool` | agente | Erro não previsto; o stack trace está no campo `exception`. |
| `requisição atendida` | API mock | Método, caminho, status e duração. |

Para seguir uma conversa:
`docker compose logs | grep <id da sessão>`.

### Métricas

| Métrica | Atributos | Origem |
|---|---|---|
| `gen_ai.execute_tool.duration` | nome da tool | ADK |
| `atendimento.tool.chamadas` | `tool`, `resultado` | este projeto |
| `atendimento.api.retries` | `operacao`, `motivo` | este projeto |
| `atendimento.api.erros` | `operacao`, `codigo` | este projeto |
| `atendimento.api.duracao` | `operacao`, `resultado` | este projeto |

### Traces

Com `OTEL_DESTINO=console` os spans saem no terminal. Com `otlp`, vão para o
coletor em `OTEL_EXPORTER_OTLP_ENDPOINT`. Com `gcp`, para o Cloud Trace.

## Quando algo dá errado

| Sintoma | Causa provável | O que fazer |
|---|---|---|
| O agente responde "dificuldade técnica" | Falha na chamada ao modelo. | Ver `chamada ao modelo falhou` no log. Se for 429, é cota da chave. Se for 503 ou 504, o modelo está sobrecarregado: esperar ou trocar `MODELO`. |
| Tool devolve `indisponivel` | API fora do ar ou lenta. | Ver as linhas de nova tentativa e a métrica `atendimento.api.retries`. |
| `indisponivel` ao abrir reembolso | A API pode ter gravado sem conseguir responder. | Consultar o pedido. Repetir a operação é seguro: a chave de idempotência é a mesma. |
| Tool devolve `nao_autorizado` | `API_TOKEN` diferente no agente e na API. | Conferir a variável nos dois serviços. |
| Tool devolve `configuracao` | Variável obrigatória ausente ou inválida. | O log diz qual. |
| Tool devolve `busca_indisponivel` | Agent Search sem credencial, sem o extra `gcp` ou fora do ar. | Ver `busca de políticas falhou` no log. |
| A conversa "esqueceu" tudo | O processo reiniciou; a sessão é em memória. | Esperado. Ver a decisão 5. |
| A confirmação não aparece | O canal não trata `adk_request_confirmation`. | Usar a página de conversa ou responder pela API, como em `tests/apoio.py`. |

## Deploy no Cloud Run

Este passo a passo não foi executado: a máquina onde o projeto foi feito não tem
`gcloud` nem projeto GCP. Os comandos seguem a documentação do ADK
(<https://adk.dev/deploy/cloud-run/>) e a do `gcloud`.

São dois serviços com a mesma imagem. As sessões ficam em memória, então o
agente roda com uma instância só.

```bash
export PROJETO=<seu-projeto>
export REGIAO=southamerica-east1
gcloud config set project $PROJETO
gcloud services enable run.googleapis.com cloudbuild.googleapis.com \
  artifactregistry.googleapis.com secretmanager.googleapis.com

# 1. Segredos no Secret Manager (nada no repositório nem na imagem)
printf '%s' "<chave do Gemini>" | gcloud secrets create GOOGLE_API_KEY --data-file=-
printf '%s' "$(openssl rand -hex 32)" | gcloud secrets create API_TOKEN --data-file=-

# 2. Conta de serviço com acesso só a esses segredos
gcloud iam service-accounts create atendimento-demo
export CONTA=atendimento-demo@$PROJETO.iam.gserviceaccount.com
for SEGREDO in GOOGLE_API_KEY API_TOKEN; do
  gcloud secrets add-iam-policy-binding $SEGREDO \
    --member="serviceAccount:$CONTA" --role="roles/secretmanager.secretAccessor"
done

# 3. Imagem
gcloud artifacts repositories create atendimento --repository-format=docker --location=$REGIAO
export IMAGEM=$REGIAO-docker.pkg.dev/$PROJETO/atendimento/app:v1
gcloud builds submit --tag $IMAGEM

# 4. API mock
gcloud run deploy logibr-api-mock --image $IMAGEM --region $REGIAO \
  --service-account $CONTA --command python --args=-m,api_mock \
  --set-secrets API_TOKEN=API_TOKEN:latest \
  --allow-unauthenticated --max-instances 1
export API_URL=$(gcloud run services describe logibr-api-mock --region $REGIAO --format 'value(status.url)')

# 5. Agente
gcloud run deploy atendimento --image $IMAGEM --region $REGIAO \
  --service-account $CONTA \
  --set-secrets GOOGLE_API_KEY=GOOGLE_API_KEY:latest,API_TOKEN=API_TOKEN:latest \
  --set-env-vars API_BASE_URL=$API_URL,OTEL_DESTINO=gcp \
  --no-allow-unauthenticated --max-instances 1 --memory 1Gi
```

Observações:

- **API mock aberta**: `--allow-unauthenticated` vale só para a API mock, que tem
  dados fictícios e exige o bearer token. Uma API real ficaria em rede privada.
- **Agente fechado**: `--no-allow-unauthenticated` porque a interface do ADK é de
  desenvolvimento e não tem login. Para acessar:
  `gcloud run services proxy atendimento --region $REGIAO` e abrir
  <http://localhost:8080>. Para dar acesso a outra pessoa, conceda
  `roles/run.invoker` à conta dela.
- **Cloud Trace e Cloud Monitoring**: com `OTEL_DESTINO=gcp`, a conta de serviço
  precisa de `roles/cloudtrace.agent` e `roles/monitoring.metricWriter`.
- **Agent Search** (antigo Vertex AI Search): crie um data store com os arquivos de `docs/politicas`,
  defina `POLITICAS_BACKEND=vertex` e `VERTEX_SEARCH_DATASTORE`, e conceda
  `roles/discoveryengine.viewer` à conta de serviço.
- **Gemini pelo Vertex AI, sem chave**: troque o segredo `GOOGLE_API_KEY` por
  `GOOGLE_GENAI_USE_ENTERPRISE=True`, `GOOGLE_CLOUD_PROJECT` e
  `GOOGLE_CLOUD_LOCATION`, e conceda `roles/aiplatform.user`.

## Mostrar o serviço para outras pessoas

Nenhuma das duas formas abaixo foi executada neste projeto.

- **Túnel temporário**: com o compose rodando na sua máquina, um túnel gera um
  endereço público que vale enquanto o comando estiver aberto. Exemplo:
  `cloudflared tunnel --url http://localhost:8080`. Não exige conta em nuvem.
- **Cloud Run**: o passo a passo acima, que deixa um endereço fixo no ar.

Antes de divulgar o endereço:

- Defina `ACESSO_SENHA` com um valor longo e aleatório
  (`openssl rand -base64 24`). O navegador pede usuário e senha: o usuário pode
  ser qualquer um. É uma trava de demonstração, não autenticação (decisão 31).
- Use `INTERFACE_WEB=false` para desligar a interface do ADK, que mostra
  sessões e traces de todos.
- Sem a senha, quem tiver o endereço conversa com o agente e gasta a cota da
  sua chave do Gemini.
- Defina um limite de gasto na chave do Gemini.
- Todos os dados são fictícios, mas as conversas ficam na memória do processo
  até ele reiniciar.

## Limites conhecidos

- Sessões em memória: uma instância, sem histórico depois de reiniciar.
- A API mock guarda os reembolsos em memória.
- A página de conversa é uma demonstração: sem login, sem histórico e sem
  resposta em tempo real (o texto chega inteiro, de uma vez).
- A interface do ADK é de desenvolvimento e só existe em inglês.
- Sem limite de requisições por usuário: quem alcança o serviço gasta a cota da
  chave do Gemini.
