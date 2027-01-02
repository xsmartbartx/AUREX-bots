# Obraz bota na akcje i jego strażnika. Budowanie z głównego katalogu repozytorium:
#   docker build --platform linux/arm64 -f ops/stocks/Dockerfile -t aurex-bots:local .
#
# W obrazie jest kod, konfiguracja i raporty z badań, a nie ma kluczy, danych ani narzędzi deweloperskich.
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS build
RUN pip install --no-cache-dir --disable-pip-version-check uv==0.11.32
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_NO_CACHE=1 UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Zależności osobno, żeby zmiana kodu nie pobierała ich od nowa. Bez silnika backtestów: bot go
# nie używa, a zajmuje większość obrazu.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project \
    --no-install-package nautilus-trader --no-install-package pandas --no-install-package pyarrow
COPY README.md ./
COPY src src
RUN uv sync --locked --no-dev --no-editable \
    --no-install-package nautilus-trader --no-install-package pandas --no-install-package pyarrow

FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
RUN groupadd --gid 10001 aurex \
    && useradd --uid 10001 --gid aurex --no-create-home --shell /usr/sbin/nologin aurex \
    && install -d -o aurex -g aurex -m 700 /app/data /var/lib/aurex/view /var/lib/aurex/inbox \
        /var/lib/aurex/console /var/lib/aurex/lab
WORKDIR /app
COPY --from=build /app/.venv .venv
COPY config config
COPY docs/strategies/results docs/strategies/results
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
ENTRYPOINT ["aurex-bots"]
CMD ["stocks", "--help"]
ARG COMMIT=local
LABEL org.opencontainers.image.revision=$COMMIT
