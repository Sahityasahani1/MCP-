# Single-Container Production Dockerfile for Hugging Face Spaces / Render / Railway
FROM node:20-bookworm-slim AS frontend-builder

WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
ARG NEXT_PUBLIC_API_URL=""
ENV NEXT_PUBLIC_API_URL=${NEXT_PUBLIC_API_URL}
ARG API_PROXY_TARGET="http://127.0.0.1:8000"
ENV API_PROXY_TARGET=${API_PROXY_TARGET}
RUN npm run build


FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# Copy glibc-compatible Node.js runtime binary from bookworm builder
COPY --from=frontend-builder /usr/local/bin/node /usr/local/bin/node

# Install Python backend and FastMCP dependencies
COPY backend/requirements.txt ./backend_requirements.txt
COPY mcp_server/requirements.txt ./mcp_requirements.txt
RUN pip install --no-cache-dir -r ./backend_requirements.txt -r ./mcp_requirements.txt

# Copy backend, MCP server, startup script, and built Next.js frontend
COPY backend/ ./backend/
COPY mcp_server/ ./mcp_server/
COPY deploy/start_single_container.sh ./deploy/start_single_container.sh
COPY --from=frontend-builder /frontend/package.json ./frontend/package.json
COPY --from=frontend-builder /frontend/next.config.mjs ./frontend/next.config.mjs
COPY --from=frontend-builder /frontend/public ./frontend/public
COPY --from=frontend-builder /frontend/.next ./frontend/.next
COPY --from=frontend-builder /frontend/node_modules ./frontend/node_modules

# Strip any Windows CRLF and create UID 1000 non-root user (required by Hugging Face Spaces)
RUN sed -i 's/\r$//' /app/deploy/start_single_container.sh \
    && chmod +x /app/deploy/start_single_container.sh \
    && useradd -m -u 1000 user \
    && mkdir -p /app/data/raw /app/data/sessions /app/data/cache /app/processed_data \
    && chown -R user:user /app

USER user
ENV HOME=/home/user \
    PATH="/home/user/.local/bin:${PATH}" \
    PYTHONPATH="/app:/app/backend:/app/mcp_server" \
    NODE_ENV=production \
    PORT=7860

EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=45s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT}/api/health" || exit 1

CMD ["bash", "/app/deploy/start_single_container.sh"]
