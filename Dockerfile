FROM python:3.12-slim

# Unbuffered stdout, or `docker logs` shows nothing until the buffer fills.
# LOG_FILE empty = log to stdout (rotated by Docker) instead of an ever-growing
# connection.log inside the container.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LOG_FILE=

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Credentials come from a .env mounted at /app/.env (read by python-dotenv,
# which handles quoted values) or from plain environment variables.
CMD ["python", "watch_trains.py"]
