FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends nodejs npm curl ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY app/ ./app/
COPY scripts/codespace_start.sh scripts/render_start.sh scripts/seed_catalog.py scripts/stage_demo_games.py scripts/persona_tx.js ./scripts/
COPY tests/__init__.py tests/ed25519_testutil.py ./tests/
COPY data_seed/ ./data_seed/
COPY solana-sidecar/package.json solana-sidecar/package-lock.json ./solana-sidecar/
RUN cd solana-sidecar && npm ci --omit=dev --no-audit --no-fund
COPY solana-sidecar/index.js solana-sidecar/codespace-setup.js solana-sidecar/create-tree.js ./solana-sidecar/
COPY requirements.txt RULES.md ./
RUN mkdir -p data .codespace-secrets .codespace-run/logs
ENV SOLANA_CLUSTER=devnet DEMO_MODE=0 PORT=7860
CMD ["bash", "scripts/render_start.sh"]
