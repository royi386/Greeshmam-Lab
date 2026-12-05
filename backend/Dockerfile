FROM python:3.12.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
COPY requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY start.mp3 ./start.mp3

RUN useradd --create-home --uid 10001 portal \
    && mkdir -p /data/uploads /data/extracted /data/stems /data/exports \
    && chown -R portal:portal /app /data
USER portal

EXPOSE 8000

FROM runtime AS test
USER root
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY tests ./tests
COPY pytest.ini ./pytest.ini
USER portal
CMD ["python", "-m", "pytest", "-q"]
