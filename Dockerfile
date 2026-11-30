# mealie-mcp: MCP server exposing a small, fixed set of Mealie recipe tools.
# Base image: python 3.13.18 slim as at 20261129 https://hub.docker.com/_/python
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-deps --root-user-action=ignore -r requirements.txt
COPY mealie_mcp ./mealie_mcp

# Runs as a fixed non-root UID so the pod can use runAsNonRoot and a read-only root filesystem.
USER 10001:10001
EXPOSE 8000
ENTRYPOINT ["python", "-m", "mealie_mcp"]
