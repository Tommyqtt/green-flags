FROM python:3.11-slim

RUN apt-get update && apt-get install -y chromium chromium-driver --no-install-recommends && rm -rf /var/lib/apt/lists/*

WORKDIR /app

RUN pip install uv --no-cache-dir

COPY pyproject.toml ./
RUN uv sync --no-dev

# Install Playwright browser
RUN uv run playwright install chromium

COPY src/ ./src/

EXPOSE 8001

ENV MCP_TRANSPORT=sse
ENV MCP_SSE_PORT=8001

CMD ["uv", "run", "python", "-m", "media_crawler_mcp.server"]
