FROM ghcr.io/astral-sh/uv:0.7.16 AS uv
FROM python:3.12-slim
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
COPY docs ./docs
RUN uv sync --locked --no-dev --no-editable && useradd --create-home --uid 10001 veilix \
    && install -d -o veilix -g veilix -m 0700 /state
ENV PATH="/app/.venv/bin:$PATH"
USER veilix
EXPOSE 8000
CMD ["uvicorn", "veilix.api.main:app", "--host", "0.0.0.0", "--no-access-log"]
