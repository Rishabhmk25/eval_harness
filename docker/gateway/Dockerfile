FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --gid 1000 harness \
    && useradd --uid 1000 --gid 1000 --create-home --shell /usr/sbin/nologin harness \
    && mkdir -p /app \
    && chown 1000:1000 /app

WORKDIR /app
USER 1000:1000
CMD ["python", "-m", "harness.proxy.server"]
