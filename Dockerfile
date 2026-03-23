FROM python:3.12-alpine

RUN apk add --no-cache git

RUN git config --global --add safe.directory /app

WORKDIR /app

CMD sh -c 'if [ "$USE_GIT" = "true" ] && [ -d ".git" ]; then git pull; elif [ "$USE_GIT" = "true" ]; then git clone $REPO_URL .; fi && pip install -r requirements.txt -q && python watch_trains.py'