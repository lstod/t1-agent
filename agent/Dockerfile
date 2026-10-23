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

# The embedding model ships in the image so the running containers never download it; with
# HF_HUB_OFFLINE set, any other retrieval.embedding_model fails to load. The snapshot check
# fails the build if the published weights change, since kb_index records only the name.
ENV FASTEMBED_CACHE_PATH=/opt/models
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5')" \
 && test -d /opt/models/models--Qdrant--bge-small-en-v1.5-onnx-Q/snapshots/aa8f8b060edb00e03bfdd08813a2949946c8ba55
ENV HF_HUB_OFFLINE=1

COPY agent ./agent
COPY deployments ./deployments
# Search imports the indexer for its chunker version and corpus hash. Without the repo
# mounted there are no kb/docs, so search reports index_stale.
COPY kb/indexer.py ./kb/indexer.py
# code_sha256 reads these harness files (agent/codehash.py HARNESS_FILES) at startup.
COPY eval/harness.py eval/simulator.py eval/scenario.py eval/rundir.py ./eval/

EXPOSE 8000
CMD ["uvicorn", "agent.app:app", "--host", "0.0.0.0", "--port", "8000"]
