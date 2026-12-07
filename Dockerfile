# The app as one container: the page, the API and the Temporal worker in one process, on port 8080.
# Fits a locked-down host: runs as a non-root user (1654) with a read-only disk; it writes only under /tmp (the
# database, uploaded photos and new reads, filled from seed/ on first start). Keys come from the host's secret store as
# environment variables, never from a file in the image (.dockerignore keeps .env out).
#
#   docker build -t caretaker-poc .                  # runs the tests and offline evals first (the test stage)
#   docker run -p 8080:8080 --read-only --tmpfs /tmp caretaker-poc
#
# Settings for a hosted run are in docs/HOSTING.md.

FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY app app
COPY seed seed
COPY scripts scripts

# Tests and offline evals (no model, no keys, no servers: the live tests skip themselves; bills are read on the CPU).
FROM base AS test
COPY tests tests
COPY evals evals
COPY pytest.ini .gitignore Dockerfile .dockerignore ./
RUN python -m pytest -q -p no:cacheprovider && python -m evals.run && touch /tmp/checked

FROM base AS app
# The image is only built when the test stage passed.
COPY --from=test /tmp/checked /app/.checked
ENV HOME=/tmp \
    ENV_FILE=/tmp/caretaker/no.env \
    DB_PATH=/tmp/caretaker/poc.db \
    PHOTO_DIR=/tmp/caretaker/photos \
    READ_CACHE=/tmp/caretaker/drafts \
    TEMPORAL_QUEUE_PREFIX=hosted-
USER 1654:1654
EXPOSE 8080
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--forwarded-allow-ips", "*"]
