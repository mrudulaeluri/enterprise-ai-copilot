FROM ghcr.io/astral-sh/uv:0.13.5 AS uv

FROM python:3.12-slim-trixie AS dependencies
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# Install dependencies first, so this layer is reused when only the code changes.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project

FROM dependencies AS build
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

# The embedding model and the CPU build of PyTorch. Keep the revision equal to
# copilot/embeddings.py, a test compares them.
FROM dependencies AS model
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project --extra embeddings \
    # PyTorch's own tests and its C++ headers are not needed to run a model.
    && rm -r .venv/lib/python3.12/site-packages/torch/test \
        .venv/lib/python3.12/site-packages/torch/include
RUN HF_HOME=/models /app/.venv/bin/python -c "from huggingface_hub import snapshot_download; \
    snapshot_download('sentence-transformers/all-MiniLM-L6-v2', \
    revision='1110a243fdf4706b3f48f1d95db1a4f5529b4d41', \
    allow_patterns=['*.json', 'vocab.txt', '1_Pooling/*', 'model.safetensors'])" \
    # The container runs as another user, and some of the files are private.
    && chmod -R a+rX /models

FROM python:3.12-slim-trixie AS runtime
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin copilot
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
WORKDIR /app
USER 10001

# Ingest and search. The code comes last and is not installed, so that a change to it
# does not copy the large layers again.
FROM runtime AS embeddings
COPY --from=model /models /models
COPY --from=model /app/.venv /app/.venv
COPY src ./src
ENV PYTHONPATH=/app/src HF_HOME=/models HF_HUB_OFFLINE=1

# The API and the other jobs, without the model.
FROM runtime AS api
COPY --from=build /app/.venv /app/.venv
EXPOSE 8000
CMD ["uvicorn", "copilot.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
