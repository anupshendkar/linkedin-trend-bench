FROM python:3.12-slim

ENV MPLBACKEND=Agg \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl git ca-certificates build-essential procps time jq && \
    curl -fsSL https://deb.nodesource.com/setup_22.x | bash - && \
    apt-get install -y --no-install-recommends nodejs && \
    npm install -g @earendil-works/pi-coding-agent && \
    pip install --no-cache-dir matplotlib pydantic requests && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

WORKDIR /workspace
