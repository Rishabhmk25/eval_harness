FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN command -v tar >/dev/null 2>&1 \
    || (apt-get update && apt-get install -y --no-install-recommends tar && rm -rf /var/lib/apt/lists/*)

RUN groupadd --gid 1000 harness \
    && useradd --uid 1000 --gid 1000 --create-home --shell /usr/sbin/nologin harness \
    && mkdir -p /workspace \
    && chown 1000:1000 /workspace

RUN install -d -m 0555 /opt/harness
COPY --chmod=0444 shared/transfer.py /opt/harness/transfer.py
COPY --chmod=0444 shared/deadline.py /opt/harness/deadline.py

WORKDIR /workspace
USER 1000:1000
CMD ["python", "--version"]
