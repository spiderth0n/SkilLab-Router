FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    SKILLAB_ROUTER_HOME=/data
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install ".[langgraph]" && useradd --create-home --uid 10001 router && mkdir -p /data && chown router /data
USER router
EXPOSE 8788
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8788/healthz', timeout=4).status == 200 else 1)"
CMD ["skillab-router", "--persist", "serve", "--host", "0.0.0.0", "--port", "8788"]
