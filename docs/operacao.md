# Operação

## Subir o serviço

### Com Docker (agente e API mock)

```bash
cp .env.example .env     # preencha GOOGLE_API_KEY e API_TOKEN
docker compose up --build
```

A página de conversa, em português, fica em <http://localhost:8080>. A
interface de desenvolvimento do ADK, em inglês, fica em
<http://localhost:8080/dev-ui/>, com `WEB_UI=true` (o valor do `.env.example`). O compose lê `.env` e `.env.local`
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
| `MODEL` | `gemini-3.5-flash-lite` | Modelo do agente. |
| `MODEL_TIMEOUT_S` | `30` | Prazo de cada chamada ao modelo (mínimo 10). |
| `API_BASE_URL` | `http://localhost:8001` | Endereço da API corporativa. |
| `API_TIMEOUT_S` | `5` | Timeout de cada etapa da chamada HTTP. |
| `API_MAX_ATTEMPTS` | `3` | Total de tentativas por chamada à API. |
| `POLICIES_BACKEND` | `local` | `local` ou `vertex`. |
| `POLICIES_DIR` | `docs/politicas` | Pasta dos documentos do índice local. |
| `VERTEX_SEARCH_DATASTORE` | sem padrão | Data store do Agent Search, quando o backend é `vertex`. O script de indexação imprime o valor. |
| `LOG_LEVEL` | `INFO` | Nível do log. |
| `OTEL_DESTINATION` | `none` | `console`, `otlp`, `gcp` ou `none`. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | sem padrão | Coletor, quando o destino é `otlp`. |
| `OTEL_TRACES_SAMPLER` | padrão do SDK | `always_on` grava o trace de toda requisição. Necessário no Cloud Run para ver as conversas. |
| `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT` | `NO_CONTENT` | Mantém prompt e resposta fora dos spans. |
| `OTEL_RESOURCE_ATTRIBUTES` | padrão do SDK | Fora do Google Cloud, com destino `gcp`: `cloud.region=<região>`, sem a qual o Cloud Monitoring recusa as métricas. No Cloud Run, a região é detectada. |
| `GOOGLE_CLOUD_PROJECT` | sem padrão | Id do projeto. Com ele, cada linha de log leva o campo `logging.googleapis.com/trace`, que liga o log ao trace no Cloud Logging. O projeto da exportação de telemetria vem da credencial, não desta variável. |
| `ACCESS_PASSWORD` | vazia | Senha digitada na página de entrada (`GET /` sem sessão, `POST /login`). Certa, o servidor grava um cookie assinado de 4 horas, cuja chave é derivada desta senha: trocá-la encerra todas as sessões de acesso. Sem sessão, a API responde 401. Vazia: sem página de entrada, e a conversa abre direto (só na própria máquina). Segredo (decisão 51). |
| `WEB_UI` | `false` | `true` liga a interface do ADK (`/dev-ui/`) e todas as rotas da API, para uso na própria máquina; o `.env.example` traz `true`. Com `false`, só as rotas que a página usa respondem, e as outras dão 404 (decisão 39). O servidor recusa subir com `true` e `ACCESS_PASSWORD` definida (decisão 40). |
| `API_REQUESTS_PER_MINUTE`, `API_REQUESTS_PER_DAY` | `20`, `300` | Orçamento de requisições à API (criação de sessão e mensagens), do servidor inteiro. Passou, 429 até a janela andar (decisão 42). Só com `WEB_UI=false`. |
| `API_REQUESTS_PER_VISITOR_PER_MINUTE`, `API_REQUESTS_PER_VISITOR_PER_DAY` | `10`, `60` | O mesmo orçamento por IP de visitante. Só liga com `PROXY_SECRET`, quando o IP é confiável. |
| `PROXY_SECRET` | vazia | Segredo que o Worker do Cloudflare manda em `X-Proxy-Secret`. Definida, o servidor responde 403 a quem não o traz, isto é, a quem chama o `run.app` direto (decisão 47). Segredo. |
| `MAX_MODEL_CALLS_PER_MESSAGE` | `8` | Teto de chamadas ao modelo em uma mensagem. O padrão do ADK é 500. |
| `HOST`, `PORT` | `127.0.0.1`, `8080` | Onde o servidor escuta. |
| `EVAL_POLICIES_BACKEND` | vazia | Só nos testes com o modelo real: `vertex` roda os testes contra o Agent Search, em vez do índice local (ver "Agent Search para a busca de políticas"). |

## Simular falhas da API

As taxas são frações de 0 a 1, lidas a cada requisição pela API mock.

| Variável | Efeito |
|---|---|
| `MOCK_5XX_RATE=0.5` | Metade das requisições responde 503, sem processar. |
| `MOCK_429_RATE=0.3` | 30% respondem 429 com `Retry-After: 1`. |
| `MOCK_TIMEOUT_RATE=0.2` | 20% são processadas e a resposta é segurada. |
| `MOCK_TIMEOUT_DELAY_S=10` | Quanto tempo a resposta é segurada. |

Uma variável da API mock não simula falha e serve à demonstração pública:

| Variável | Efeito |
|---|---|
| `MOCK_DATA_PER_CONVERSATION=true` | Cada conversa enxerga a própria cópia dos pedidos. O reembolso que um visitante abre não muda o exemplo do visitante seguinte. Sem ela, o estado é um só, como em um banco de verdade. |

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
| `tool executed` | agente | Uma tool terminou; `result` é `ok` ou o código do erro. |
| `transient API failure, retrying` | agente | O cliente HTTP vai tentar de novo. |
| `model call failed` | agente | Timeout, 503 ou cota do Gemini. |
| `unexpected tool failure` | agente | Erro não previsto; o stack trace está no campo `exception`. |
| `policy search failed` | agente | A busca de políticas falhou; a tool devolveu `search_unavailable`. |
| `malformed order from the API` | agente | A API devolveu um pedido que não passa na validação (por exemplo, valor como número em vez de texto). |
| `conversation without an identified customer` | agente | A tool não achou o cliente no estado da sessão e recusou (decisão 48). Não deveria acontecer: o servidor grava o cliente antes de a conversa começar. |
| `model call limit reached` | agente | Uma mensagem chegou ao teto de `MAX_MODEL_CALLS_PER_MESSAGE`; o cliente recebeu uma resposta educada no lugar da oitava chamada. Sinal de modelo em laço. |
| `instruction leak blocked` | agente | Uma resposta continha o canário ou copiava uma frase da instrução e foi trocada por uma recusa (decisão 49). Sinal de tentativa de extrair a instrução. |
| `page opened` | agente | Alguém abriu a página de conversa, com IP, país e navegador. |
| `login failed`, `login succeeded` | agente | Tentativa de entrada, com IP, país e navegador, nunca com o que foi digitado. |
| `request served` | API mock | Método, caminho, status e duração. |

As travas do servidor não gravam linha própria. O 403 de quem não veio pelo
Worker, o 401 sem sessão, o 404 das rotas fechadas, o 400 e o 413 do corpo e o
429 do orçamento só aparecem no registro de requisições do Cloud Run (a última
consulta de "Ver quem acessou").

Para seguir uma conversa:
`docker compose logs | grep <id da sessão>`.

### Métricas

| Métrica | Atributos | Origem |
|---|---|---|
| `gen_ai.execute_tool.duration` | nome da tool | ADK |
| `support_agent.tool.calls` | `tool`, `result` | este projeto |
| `support_agent.api.retries` | `operation`, `reason` | este projeto |
| `support_agent.api.errors` | `operation`, `code` | este projeto |
| `support_agent.api.duration` | `operation`, `result` | este projeto |

### Traces

Com `OTEL_DESTINATION=console` os spans saem no terminal. Com `otlp`, vão para o
coletor em `OTEL_EXPORTER_OTLP_ENDPOINT`. Com `gcp`, para o Cloud Trace.

## Quando algo dá errado

| Sintoma | Causa provável | O que fazer |
|---|---|---|
| O agente responde "dificuldade técnica" | Falha na chamada ao modelo. | Ver `model call failed` no log. Se for 429, é cota da chave. Se for 503 ou 504, o modelo está sobrecarregado: esperar ou trocar `MODEL`. |
| Tool devolve `unavailable` | API fora do ar ou lenta. | Ver as linhas de nova tentativa e a métrica `support_agent.api.retries`. |
| `unavailable` ao abrir reembolso | A API pode ter gravado sem conseguir responder. | Consultar o pedido. Repetir a operação é seguro: a chave de idempotência é a mesma. |
| Tool devolve `unauthorized` | `API_TOKEN` diferente no agente e na API. | Conferir a variável nos dois serviços. |
| Tool devolve `configuration` | Variável obrigatória ausente ou inválida. | O log diz qual. |
| Tool devolve `search_unavailable` | Agent Search sem credencial, sem o extra `gcp` ou fora do ar. | Ver `policy search failed` no log. |
| A conversa "esqueceu" tudo | O processo reiniciou; a sessão é em memória. | Esperado. Ver a decisão 5. |
| A confirmação não aparece | O canal não trata `adk_request_confirmation`. | Usar a página de conversa ou responder pela API, como em `tests/helpers.py`. |
| Tudo responde 403 "Acesse a demonstração pelo endereço dela." | O acesso foi pelo `run.app` direto, ou o `PROXY_SECRET` do servidor e o do Worker são diferentes. | Entrar pelo domínio. Se o domínio também dá 403, gravar o mesmo valor nos dois (ver "Trocar os segredos"). |
| A página avisa que o limite de uso foi atingido (429) | Orçamento global ou por IP esgotado (decisões 42 e 47). Tentativas de entrada também contam. | Esperar a janela andar; o cabeçalho `Retry-After` traz o tamanho da menor janela cheia (60 s ou um dia), não o tempo que falta. O registro de requisições do Cloud Run mostra quantos 429 e de onde. Para mudar o orçamento, `API_REQUESTS_PER_*`. |
| A senha certa volta para a página de entrada | O navegador não gravou o cookie `__Host-lia_access`, que é `Secure`: o endereço é HTTP e não é `127.0.0.1` (um IP da rede local, por exemplo). | Abrir por HTTPS ou por `http://127.0.0.1`. |
| A página de entrada aparece de novo antes das 4 horas | O visitante chegou por um link de outro site, e o cookie `SameSite=Strict` não foi mandado; ou a senha foi trocada. | Esperado nos dois casos: digitar a senha. |
| "Sua sessão expirou" no meio da conversa | Passaram 4 horas desde a entrada, ou a senha foi trocada. | Entrar de novo. A mensagem que estava sendo escrita se perde. |

## Deploy no Cloud Run

Executado em 11/12/2026, em `southamerica-east1`, com `gcloud` 595. Os comandos
abaixo são os que rodaram. São dois serviços com a mesma imagem; as sessões
ficam em memória, então o agente roda com uma instância só.

```bash
export PROJETO=<id-do-projeto>
export REGIAO=southamerica-east1
gcloud config set project $PROJETO
gcloud services enable run.googleapis.com cloudbuild.googleapis.com \
  artifactregistry.googleapis.com secretmanager.googleapis.com

# 1. Segredos no Secret Manager, guardados só na região do serviço.
#    Nada no repositório nem na imagem.
criar() { printf '%s' "$2" | gcloud secrets create "$1" --data-file=- \
  --replication-policy=user-managed --locations=$REGIAO; }
criar GOOGLE_API_KEY "<chave do Gemini>"
criar API_TOKEN "$(openssl rand -hex 32)"
criar ACCESS_PASSWORD "$(python3 -c 'import secrets; print(secrets.token_urlsafe(15), end="")')"
# O mesmo valor vai para o Worker do Cloudflare (ver "Domínio próprio").
criar PROXY_SECRET "$(openssl rand -hex 32)"

# 2. Conta de serviço: lê esses segredos e grava traces e métricas. Mais nada.
gcloud iam service-accounts create atendimento-demo
export CONTA=atendimento-demo@$PROJETO.iam.gserviceaccount.com
for SEGREDO in GOOGLE_API_KEY API_TOKEN ACCESS_PASSWORD PROXY_SECRET; do
  gcloud secrets add-iam-policy-binding $SEGREDO \
    --member="serviceAccount:$CONTA" --role=roles/secretmanager.secretAccessor
done
for PAPEL in roles/cloudtrace.agent roles/monitoring.metricWriter; do
  gcloud projects add-iam-policy-binding $PROJETO \
    --member="serviceAccount:$CONTA" --role=$PAPEL --condition=None
done

# 3. Imagem. Antes de enviar, confira que nenhum .env está na lista.
gcloud meta list-files-for-upload | grep -E '(^|/)\.env'   # só .env.example
gcloud artifacts repositories create atendimento --repository-format=docker --location=$REGIAO
export IMAGEM=$REGIAO-docker.pkg.dev/$PROJETO/atendimento/app:$(git rev-parse --short HEAD)
gcloud builds submit --region $REGIAO --tag $IMAGEM .

# 4. API mock: pública, protegida pelo bearer token, com dados fictícios.
gcloud run deploy logibr-api-mock --image $IMAGEM --region $REGIAO \
  --service-account $CONTA --command python --args=-m,api_mock \
  --set-secrets API_TOKEN=API_TOKEN:latest \
  --set-env-vars MOCK_DATA_PER_CONVERSATION=true \
  --allow-unauthenticated --max-instances 1 --memory 512Mi
export API_URL=$(gcloud run services describe logibr-api-mock --region $REGIAO --format 'value(status.url)')

# 5. Agente: público, atrás da senha, com a interface do ADK desligada e só
#    acessível pelo Worker. Publique o Worker com o segredo ANTES: sem o
#    cabeçalho dele, o servidor responde 403 a tudo.
gcloud run deploy atendimento --image $IMAGEM --region $REGIAO \
  --service-account $CONTA \
  --set-secrets GOOGLE_API_KEY=GOOGLE_API_KEY:latest,API_TOKEN=API_TOKEN:latest,ACCESS_PASSWORD=ACCESS_PASSWORD:latest,PROXY_SECRET=PROXY_SECRET:latest \
  --set-env-vars API_BASE_URL=$API_URL,OTEL_DESTINATION=gcp,OTEL_TRACES_SAMPLER=always_on,WEB_UI=false,GOOGLE_CLOUD_PROJECT=$PROJETO \
  --allow-unauthenticated --max-instances 1 --memory 1Gi

# Endereço e senha para passar a quem vai ver:
gcloud run services describe atendimento --region $REGIAO --format 'value(status.url)'
gcloud secrets versions access latest --secret=ACCESS_PASSWORD
```

Uma versão nova é só o passo 3 (build) seguido de
`gcloud run deploy <serviço> --image $IMAGEM --region $REGIAO` para cada serviço:
as demais configurações são mantidas.

A API mock fica aberta na internet porque tem dados fictícios e exige o bearer
token. Uma API corporativa real ficaria em rede privada.

### O que o primeiro deploy ensinou

- **A API de telemetria exige o id do projeto no recurso do OpenTelemetry.** Sem
  o atributo `gcp.project_id`, cada lote de spans e métricas voltava com erro
  400. A correção está em `configure_telemetry`
  (`support_agent/observability.py`). As métricas exigem também uma região: no
  Cloud Run ela é detectada; fora do Google Cloud, defina
  `OTEL_RESOURCE_ATTRIBUTES=cloud.region=<região>`.
- **O Cloud Run decide a amostragem dos traces.** Ele marca cada requisição como
  amostrada ou não, e o SDK respeita. Sem `OTEL_TRACES_SAMPLER=always_on`, quase
  nenhuma conversa aparecia no Cloud Trace. Em produção, com tráfego real, o
  certo é uma taxa (`parentbased_traceidratio`), não 100%.
- **Erros de uma revisão antiga continuam no log por alguns minutos.** A
  instância anterior segue viva depois do deploy. Filtre por
  `resource.labels.revision_name` antes de concluir que a correção não funcionou.
- **`/healthz` responde 404 no endereço público.** O Cloud Run reserva esse
  caminho. O healthcheck do compose continua usando-o localmente.
- **Os dados da API mock zeram quando o serviço dorme.** Depois de alguns
  minutos sem acesso a instância é desligada, e os reembolsos abertos somem.
- **Com os dados compartilhados, o primeiro visitante gastava o exemplo.** O
  pedido LBR-1001 só pode ser reembolsado uma vez, então quem chegasse depois
  via "já reembolsado" no lugar da confirmação. O teste pelo subdomínio falhou
  exatamente assim. Por isso a API mock da demonstração roda com
  `MOCK_DATA_PER_CONVERSATION=true` (decisão 34).

### Domínio próprio

O mapeamento de domínio do Cloud Run não existe em `southamerica-east1`, e o
balanceador de carga do Google tem custo fixo mensal. O domínio próprio sai por
um Worker do Cloudflare, que só repete a requisição para o endereço `run.app`
(`infra/cloudflare/worker.js`). Exige que o DNS do domínio esteja no Cloudflare.

```bash
cd infra/cloudflare
npx wrangler login      # abre o navegador; uma vez por máquina
# O segredo que prova ao servidor que a requisição passou pelo Worker. Pela
# entrada padrão, sem aparecer na tela nem no histórico do shell:
gcloud secrets versions access latest --secret=PROXY_SECRET | npx wrangler secret put PROXY_SECRET
npx wrangler deploy     # publica o Worker e cria o registro DNS e o certificado
```

O endereço e o destino ficam em `infra/cloudflare/wrangler.toml` (`pattern` e
`ORIGIN`). Conferido pelo domínio próprio: sem sessão, a página de entrada; o
cookie da sessão de acesso passa pelo Worker nos dois sentidos, e a conversa
completa funciona depois de entrar.

- **A senha e o cookie de acesso são conferidos pelo servidor do agente.** O
  Worker não autentica ninguém nem guarda nada. Com `PROXY_SECRET` no servidor, o endereço
  `run.app` responde 403 a quem não passa pelo Worker (decisão 47).
- **O Cloud Run passa a ver o IP do Cloudflare, não o do visitante.** O Worker
  repassa o IP e o país em dois cabeçalhos, e o servidor os registra ao abrir a
  página (ver "Ver quem acessou").
- **O Cloudflare injetava um script de estatística na página**, bloqueado pelo
  navegador e visível como erro no console. A página agora responde com
  `Cache-Control: no-transform`, e o script deixou de ser injetado.
- **Para desfazer:** `npx wrangler delete` na mesma pasta apaga o Worker e o
  registro do subdomínio.

### Trocar os segredos

Escrito e não executado. Os quatro segredos entram no serviço como variável de
ambiente, com a versão `latest`, e o Cloud Run lê a variável quando a instância
sobe: uma versão nova no Secret Manager não muda a instância que já está de
pé. Depois de gravar a versão nova, publique uma revisão nova, que sobe outra
instância. Como as sessões ficam em memória, as conversas abertas se perdem.

```bash
# Força uma revisão nova sem mudar a imagem nem a configuração.
nova_revisao() { gcloud run services update "$1" --region $REGIAO \
  --update-env-vars SECRETS_ROTATED_AT=$(date +%s); }

# Senha de acesso. Encerra todas as sessões de acesso: a chave do cookie vem
# dela (decisão 51). Passe a senha nova a quem vai ver.
python3 -c 'import secrets; print(secrets.token_urlsafe(15), end="")' |
  gcloud secrets versions add ACCESS_PASSWORD --data-file=-
nova_revisao atendimento

# Segredo do Worker. O servidor aceita um valor só: entre os dois passos, o
# domínio responde 403. Faça um logo depois do outro.
openssl rand -hex 32 | tr -d '\n' | gcloud secrets versions add PROXY_SECRET --data-file=-
gcloud secrets versions access latest --secret=PROXY_SECRET |
  (cd infra/cloudflare && npx wrangler secret put PROXY_SECRET)
nova_revisao atendimento

# Token da API mock: os dois serviços leem o mesmo segredo. Entre as duas
# revisões, as tools devolvem `unauthorized`.
openssl rand -hex 32 | tr -d '\n' | gcloud secrets versions add API_TOKEN --data-file=-
nova_revisao logibr-api-mock
nova_revisao atendimento

# Chave do Gemini: crie a nova no AI Studio, grave-a sem passar pela linha de
# comando (apague o arquivo depois) e apague a antiga no AI Studio depois da
# revisão nova.
gcloud secrets versions add GOOGLE_API_KEY --data-file=<arquivo com a chave>
nova_revisao atendimento
```

Depois, desative a versão antiga de cada segredo:
`gcloud secrets versions disable <número> --secret=<nome>`
(`gcloud secrets versions list <nome>` mostra os números).

### Teto diário de chamadas ao Gemini

O orçamento diário do servidor fica na memória e recomeça quando a instância
reinicia. O teto que sobrevive a isso é uma cota do Google no projeto da chave
do Gemini (o do AI Studio, `gen-lang-client-…`): "Generate requests per model
per day" do `gemini-3.5-flash-lite`, ajustada para 1.000 por dia (decisão 50).
Vale para todas as chaves desse projeto que usem o modelo. Para ver, mudar ou
desfazer: console do Google Cloud, no projeto da chave, IAM e administrador →
Cotas, filtro pelo nome da cota e pela dimensão `model`. Pela API, o ajuste é
um `consumerOverride` do Service Usage (v1beta1) no limite
`generativelanguage.googleapis.com/generate_requests_per_model_per_day`, com
`dimensions: {"model": "gemini-3.5-flash-lite"}`; apagá-lo (DELETE no nome do
override) volta ao padrão de 150.000. A criação exigiu
`forceOnly=LIMIT_DECREASE_BELOW_USAGE&forceOnly=LIMIT_DECREASE_PERCENTAGE_TOO_HIGH`,
porque o Google não conseguiu ler o uso atual. Ao trocar `MODEL`, repita o
ajuste para o modelo novo.

### Limite de gastos

O orçamento comum do Google Cloud só avisa. O que pausa o serviço é o orçamento
com limite de gastos (*spend cap*), criado pela API de orçamentos: um projeto e
um serviço por orçamento. Este projeto tem um de R$ 25 por mês para o Cloud Run.
A pausa não é imediata. Referência:
<https://docs.cloud.google.com/billing/docs/how-to/budget-api-spend-cap>.

```bash
gcloud services enable billingbudgets.googleapis.com
CONTA_FAT=$(gcloud billing projects describe $PROJETO --format='value(billingAccountName)')
curl -s -X POST "https://billingbudgets.googleapis.com/v1/$CONTA_FAT/budgets" \
  -H "Authorization: Bearer $(gcloud auth print-access-token)" \
  -H "x-goog-user-project: $PROJETO" -H "Content-Type: application/json" -d '{
    "displayName": "Limite de gastos - Cloud Run",
    "budgetFilter": {"projects": ["projects/'$PROJETO'"],
                     "services": ["services/152E-C115-5142"],
                     "creditTypesTreatment": "EXCLUDE_ALL_CREDITS", "calendarPeriod": "MONTH"},
    "amount": {"specifiedAmount": {"currencyCode": "BRL", "units": "25"}},
    "thresholdRules": [{"thresholdPercent": 0.5}, {"thresholdPercent": 0.8}, {"thresholdPercent": 1.0}],
    "notificationsRule": {"enableProjectLevelRecipients": true},
    "spendCap": {"inputState": "CONFIGURED"}}'
```

### Ver quem acessou

O servidor grava uma linha de log a cada vez que alguém abre a página de
conversa depois de entrar, com o IP, o país e o navegador do visitante:

```bash
gcloud logging read 'resource.type="cloud_run_revision"
  AND resource.labels.service_name="atendimento" AND jsonPayload.message="page opened"' \
  --freshness=7d --limit=200 \
  --format='table(timestamp.date("%d/%m %H:%M", tz="America/Sao_Paulo"), jsonPayload.visitor_ip, jsonPayload.visitor_country, jsonPayload.user_agent)'
```

O IP e o país vêm de cabeçalhos que o Worker do Cloudflare acrescenta. Com
`PROXY_SECRET` definida, só o Worker alcança o servidor, então o IP é o que o
Cloudflare viu (decisão 47).

Cada tentativa de entrada também vira uma linha, `login failed` ou
`login succeeded`, com os mesmos campos e nunca com o que foi digitado:

```bash
gcloud logging read 'resource.type="cloud_run_revision"
  AND resource.labels.service_name="atendimento" AND jsonPayload.message:"login"' \
  --freshness=7d --limit=200 \
  --format='table(timestamp.date("%d/%m %H:%M", tz="America/Sao_Paulo"), jsonPayload.message, jsonPayload.visitor_ip, jsonPayload.visitor_country)'
```

Para ver todas as requisições, inclusive as recusadas sem sessão (status 401),
use o registro de requisições do próprio Cloud Run. Pelo domínio próprio, o IP
dessa lista é o do Cloudflare:

```bash
gcloud logging read 'resource.type="cloud_run_revision"
  AND resource.labels.service_name="atendimento" AND httpRequest.requestUrl:"run.app"' \
  --freshness=7d --limit=200 \
  --format='table(timestamp.date("%d/%m %H:%M", tz="America/Sao_Paulo"), httpRequest.status, httpRequest.remoteIp, httpRequest.requestMethod, httpRequest.requestUrl, httpRequest.userAgent)'
```

A senha é a mesma para todos, então o registro mostra de onde e quando, não
quem. O texto das mensagens não é gravado; os logs do agente mostram só as
ferramentas usadas em cada conversa (`message="tool executed"`).

### Apagar tudo

O jeito mais simples é apagar o projeto inteiro, o que leva junto os serviços,
a imagem, os segredos e o código enviado ao Cloud Build:

```bash
gcloud projects delete $PROJETO
```

Para apagar só os dois serviços e manter o resto:

```bash
gcloud run services delete atendimento --region $REGIAO
gcloud run services delete logibr-api-mock --region $REGIAO
```

O limite de gastos fica na conta de faturamento e é apagado em
Faturamento → Orçamentos e alertas. O Worker e o subdomínio ficam no Cloudflare:
`npx wrangler delete` em `infra/cloudflare`.

### Agent Search para a busca de políticas

Executado em 11/12/2026. Sem isto, o serviço usa o índice local, que vai dentro
da imagem.

```bash
gcloud services enable discoveryengine.googleapis.com

# Cria o data store (com chunking) e envia docs/politicas. Usa a credencial de
# `gcloud auth application-default login`. Pode ser rodado de novo depois de
# mudar uma política; o documento leva cerca de 4 minutos para ficar pesquisável.
uv run --extra gcp python infra/agent_search/index_policies.py --project $PROJETO

gcloud projects add-iam-policy-binding $PROJETO \
  --member="serviceAccount:atendimento-demo@$PROJETO.iam.gserviceaccount.com" \
  --role=roles/discoveryengine.viewer --condition=None

gcloud run services update atendimento --region $REGIAO \
  --update-env-vars POLICIES_BACKEND=vertex,VERTEX_SEARCH_DATASTORE=projects/$PROJETO/locations/global/collections/default_collection/dataStores/logibr-policies
```

Para voltar ao índice local: `--update-env-vars POLICIES_BACKEND=local`.

O data store fica em `global`: não há localidade no Brasil. A busca tem faixa
gratuita de consultas por mês e depois é cobrada por consulta; o índice destes
documentos ocupa poucos kB. O limite de gastos do projeto cobre só o Cloud Run,
não a busca. O parser de layout usado na indexação é cobrado à parte pelo
Document AI, por página; não conferi o valor.

Os testes com o modelo real rodam contra o data store com:

```bash
EVAL_POLICIES_BACKEND=vertex \
VERTEX_SEARCH_DATASTORE=projects/$PROJETO/locations/global/collections/default_collection/dataStores/logibr-policies \
uv run --extra gcp pytest tests/eval
```

Para apagar: `gcloud` não tem comando para data store; apague em
Agent Search → Armazenamentos de dados, no console, ou junto com o projeto.

### Variações não executadas

- **Gemini pelo Vertex AI, sem chave**: troque o segredo `GOOGLE_API_KEY` por
  `GOOGLE_GENAI_USE_ENTERPRISE=True`, `GOOGLE_CLOUD_PROJECT` e
  `GOOGLE_CLOUD_LOCATION`, e conceda `roles/aiplatform.user`.
- **Túnel em vez de nuvem**: com o compose rodando na sua máquina,
  `cloudflared tunnel --url http://localhost:8080` gera um endereço público
  temporário. Defina `ACCESS_PASSWORD` e `WEB_UI=false` antes; com a senha e
  `WEB_UI=true`, o servidor não sobe.

## Antes de divulgar o endereço

- `ACCESS_PASSWORD` definida, com valor longo e aleatório: além de ser o que se
  digita na página de entrada, ela é a origem da chave que assina o cookie de
  acesso (decisão 51). É uma trava de demonstração, não autenticação (decisão 31).
  O cookie é `Secure` e com o prefixo `__Host-`: só funciona em HTTPS ou em
  `http://127.0.0.1` (o navegador trata o endereço local como seguro).
- `WEB_UI=false` (ou ausente), para desligar a interface do ADK, que mostra
  sessões e traces de todos, e fechar as rotas da API que a página não usa
  (decisão 39). Com a senha definida, o servidor recusa `WEB_UI=true`.
- Um limite de gasto: o do Cloud Run, acima, e o da chave do Gemini.
- Todos os dados são fictícios, mas as conversas ficam na memória do processo
  até ele reiniciar.

## Limites conhecidos

- Sessões em memória: uma instância, sem histórico depois de reiniciar.
- A API mock guarda os reembolsos em memória. Com os dados por conversa, guarda
  no máximo 500 conversas e descarta as mais antigas.
- O IP do visitante passa a ser um dado pessoal gravado no log, pelo prazo de
  retenção do Cloud Logging (30 dias por padrão).
- A página de conversa é uma demonstração: sem conta de usuário (a senha é uma
  só), sem histórico e sem resposta em tempo real (o texto chega inteiro, de
  uma vez).
- A interface do ADK é de desenvolvimento e só existe em inglês.
- Sem conta de usuário, o limite de uso é por IP e global (decisões 42 e 47):
  quem troca de IP ainda esgota o orçamento global e derruba a demonstração até
  a janela andar, e cada tentativa de entrada também conta, mesmo sem a senha
  (decisão 51). O teto diário durável é a cota do Gemini (decisão 50).
