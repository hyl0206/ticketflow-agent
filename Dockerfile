FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app/src \
    DATA_DIR=/app/var PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.lock ./
RUN --mount=type=secret,id=ca \
    if test -r /run/secrets/ca; then export PIP_CERT=/run/secrets/ca; fi && \
    python -m pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements.lock && \
    python -m pip check && \
    install -d -m 700 -o 10001 -g 10001 /app/var
COPY src/ticketflow_agent /app/src/ticketflow_agent
RUN chmod -R a+rX /app/src
USER 10001:10001
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:17860/health', timeout=3).read()"]
ENTRYPOINT ["python", "-m", "ticketflow_agent"]
CMD ["serve", "--demo"]
