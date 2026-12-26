# One image for every Python service; docker-compose picks the command.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app:/app/sdk/python
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY stats/ stats/
COPY sdk/ sdk/
COPY services/ services/
COPY tools/ tools/
COPY loadgen/ loadgen/
RUN useradd --uid 10001 --no-create-home trialrun \
    && mkdir -p /run/secrets /run/config /run/demo \
    && chown trialrun /run/secrets /run/config /run/demo   # named volumes inherit this owner
USER trialrun
