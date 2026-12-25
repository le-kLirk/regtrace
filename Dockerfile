# Image for the web app and the worker (not for running student tests: see sandbox/).
FROM python:3.11-slim

# git is needed by the watcher (git fetch) and the bisector (git bisect)
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

CMD ["uvicorn", "regtrace.web.app:app", "--host", "0.0.0.0", "--port", "8000"]
