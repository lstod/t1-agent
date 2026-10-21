# One image for the `agent` service and the `tools` jobs. Compose mounts the repo at /app,
# so the virtualenv lives outside it.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /uvx /bin/

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project

# The embedding model ships in the image so the running containers never download it.
# Must match retrieval.embedding_model in the deployment; search reports index_stale otherwise.
ENV FASTEMBED_CACHE_PATH=/opt/models
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5')"
ENV HF_HUB_OFFLINE=1

COPY agent ./agent
COPY deployments ./deployments
# Search imports the indexer for its chunker version and corpus hash. Without the repo
# mounted there are no kb/docs, so search reports index_stale.
COPY kb/indexer.py ./kb/indexer.py

EXPOSE 8000
CMD ["uvicorn", "agent.app:app", "--host", "0.0.0.0", "--port", "8000"]
