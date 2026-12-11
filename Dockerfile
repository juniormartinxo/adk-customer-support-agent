# Uma imagem, dois serviços: o agente (comando padrão) e a API mock
# (python -m api_mock). No Cloud Run cada um vira um serviço com esta imagem.
FROM python:3.13-slim

# uv na mesma versão usada no desenvolvimento; as dependências vêm do uv.lock.
COPY --from=ghcr.io/astral-sh/uv:0.11.10 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1

# Camada de dependências separada do código: só refaz quando o lock muda.
# --extra gcp traz Vertex AI Search, Cloud Trace e Cloud Monitoring.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --extra gcp && rm -rf /root/.cache

COPY main.py ./
COPY support_agent/ support_agent/
COPY api_mock/ api_mock/
COPY docs/politicas/ docs/politicas/
COPY web/ web/

# Processo sem privilégio de root.
RUN adduser --disabled-password --gecos "" app
USER app

ENV PATH="/app/.venv/bin:$PATH" \
    HOST=0.0.0.0 \
    PORT=8080
EXPOSE 8080

# Nenhum segredo entra na imagem: GOOGLE_API_KEY e API_TOKEN chegam por
# variável de ambiente (compose) ou pelo Secret Manager (Cloud Run).
CMD ["python", "main.py"]
