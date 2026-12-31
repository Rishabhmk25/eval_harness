FROM eval-harness-react:base
WORKDIR /app
COPY --chown=0:0 app/ /app/
USER 1000:1000
CMD ["python", "-m", "harness.proxy.service"]
