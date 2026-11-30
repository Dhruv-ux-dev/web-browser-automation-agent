# Live demo image: Streamlit app + mcp-agent + Playwright MCP server with headless Chromium.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PLAYWRIGHT_MCP_COMMAND="playwright-mcp --headless --isolated --no-sandbox --browser chromium --output-dir /tmp/playwright-output --blocked-origins http://localhost;http://127.0.0.1;http://0.0.0.0;http://169.254.169.254"

RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates gnupg \
 && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
 && apt-get install -y --no-install-recommends nodejs \
 && npm install -g @playwright/mcp@0.0.86 \
 && "$(npm root -g)/@playwright/mcp/node_modules/.bin/playwright" install --with-deps chromium \
 && apt-get clean && rm -rf /var/lib/apt/lists/* /root/.npm

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY main.py mcp_agent.config.yaml ./

RUN useradd --create-home app && chown -R app /app
USER app

EXPOSE 8501
CMD streamlit run main.py --server.port ${PORT:-8501} --server.address 0.0.0.0 --server.headless true --browser.gatherUsageStats false
