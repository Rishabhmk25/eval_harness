FROM eval-harness-react:base
WORKDIR /app
COPY --chown=0:0 app/ /app/
USER 1000:1000
RUN python -B -c "import harness.proxy.service; from openai import OpenAI"
CMD ["python", "-m", "harness.proxy.service"]
