# CampusGPU server: the web portal + API + scheduler in one container.
# Built by deploy/setup-server.sh (docker compose). Data lives in the /data volume.

# 1) the React portal
FROM node:20-alpine AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# 2) the Python server; it also serves the agent package that GPU PCs download
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 CGPU_DATA_DIR=/data
WORKDIR /app/server
COPY server/requirements.txt ./
RUN pip install -r requirements.txt
COPY server/ ./
COPY agent/ /app/agent/
COPY --from=web /web/dist /app/web/dist
RUN useradd --system --uid 1000 cgpu && mkdir -p /data && chown cgpu /data
USER cgpu
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"
CMD ["python", "run.py", "--host", "0.0.0.0", "--port", "8000"]
