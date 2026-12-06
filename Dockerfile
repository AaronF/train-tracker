# --- Web UI assets (Tailwind CSS + esbuild bundle) ---------------------------
FROM node:22-slim AS web

WORKDIR /src/web/assets
COPY web/assets/package.json web/assets/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ /src/web/
RUN npm run build

# --- Runtime -----------------------------------------------------------------
FROM python:3.12-slim

# Unbuffered stdout, or `docker logs` shows nothing until the buffer fills.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
COPY --from=web /src/web/assets/dist web/assets/dist
COPY --from=web /src/web/assets/node_modules/mqtt/dist/mqtt.min.js web/assets/node_modules/mqtt/dist/mqtt.min.js

# Credentials come from a .env mounted at /app/.env (read by python-dotenv,
# which handles quoted values) or from plain environment variables.
#
# One image, two containers:
#   backend (default):  python watch_trains.py
#   web UI on :1857:    python app.py
EXPOSE 1857
# Unraid shows this on the Docker page (the template's Icon URL overrides it).
LABEL net.unraid.docker.icon="https://raw.githubusercontent.com/AaronF/train-tracker/main/web/icon.png"
CMD ["python", "watch_trains.py"]
