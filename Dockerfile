# The app as one container: the page, the API and the Temporal worker in one process, on port 8080.
# Fits a locked-down host: runs as a non-root user (1654) with a read-only disk; it writes only under /tmp (uploaded
# photos and new reads). The data lives in PostgreSQL (DATABASE_URL, with Apache AGE for the graph). Keys come from the
# host's secret store as environment variables, never from a file in the image (.dockerignore keeps .env out).
#
#   docker build -t caretaker-poc .                  # runs the tests and offline evals first (the test stage)
#   docker run -p 8080:8080 --read-only --tmpfs /tmp -e DATABASE_URL=... caretaker-poc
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

# Tests and offline evals (no model, no keys: the live tests skip themselves; bills are read on the CPU), on a
# PostgreSQL with Apache AGE that runs inside this stage only (the PostgreSQL project's own packages), set up the way
# the hosted database is: AGE preloaded. Only local connections, which need no password.
FROM base AS test
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl \
 && install -d /usr/share/postgresql-common/pgdg \
 && curl -fsSL -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc https://www.postgresql.org/media/keys/ACCC4CF8.asc \
 && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt $(. /etc/os-release && echo $VERSION_CODENAME)-pgdg main" > /etc/apt/sources.list.d/pgdg.list \
 && apt-get update && apt-get install -y --no-install-recommends postgresql-17 postgresql-17-age \
 && rm -rf /var/lib/apt/lists/* \
 && echo "shared_preload_libraries = 'age'" > /etc/postgresql/17/main/conf.d/age.conf \
 && echo "local all all trust" > /etc/postgresql/17/main/pg_hba.conf
COPY tests tests
COPY evals evals
COPY deploy/values/bloomos-qa.yaml deploy/values/bloomos-qa.yaml
COPY pytest.ini .gitignore Dockerfile .dockerignore ./
ENV TEST_DATABASE_URL=postgresql://postgres@/postgres?host=/var/run/postgresql
RUN pg_ctlcluster 17 main start \
 && python -m pytest -q -p no:cacheprovider \
 && python -m evals.run \
 && pg_ctlcluster 17 main stop \
 && touch /tmp/checked

FROM base AS app
# The image is only built when the test stage passed.
COPY --from=test /tmp/checked /app/.checked
ENV HOME=/tmp \
    ENV_FILE=/tmp/caretaker/no.env \
    GRAPH_NAME=caretaker_graph \
    PHOTO_DIR=/tmp/caretaker/photos \
    READ_CACHE=/tmp/caretaker/drafts \
    TEMPORAL_QUEUE_PREFIX=hosted-
COPY scripts/entrypoint.sh scripts/entrypoint.sh
# The proxies whose X-Forwarded-For is believed (uvicorn reads FORWARDED_ALLOW_IPS): private addresses only, the
# gateway or ingress in a cluster. With "*", anyone could name any address and get round the sign-in's attempt limit.
# A host whose proxy has a public address sets FORWARDED_ALLOW_IPS to it.
ENV FORWARDED_ALLOW_IPS=127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16
USER 1654:1654
EXPOSE 8080
ENTRYPOINT ["sh", "/app/scripts/entrypoint.sh"]
