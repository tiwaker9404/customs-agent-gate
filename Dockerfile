# Customs: the checkpoint every agent action passes through. Self-host with `docker compose up`.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PORT=8000
WORKDIR /app

# dependencies first, so a code change doesn't reinstall them
COPY pyproject.toml ./
RUN mkdir customs && touch customs/__init__.py && pip install . && pip uninstall -y customs && rm -rf customs

# the rules, golden cases and sample data are read from the source tree, so run from it
COPY customs ./customs
COPY policies ./policies
COPY prospects ./prospects
COPY evals ./evals
COPY scripts ./scripts
COPY deploy/entrypoint.sh /entrypoint.sh
RUN pip install --no-deps -e . && useradd --create-home --uid 10001 customs \
    && mkdir -p /data && chown customs /data && chmod +x /entrypoint.sh
USER customs

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8000\")}/health', timeout=4)"
ENTRYPOINT ["/entrypoint.sh"]
CMD ["sh", "-c", "exec uvicorn customs.api:app --host 0.0.0.0 --port ${PORT} --proxy-headers"]
