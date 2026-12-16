# kb-example: API (`kb serve`), worker (`kb worker`) and MCP server (`kb mcp`) from one image.
# Build stage installs the locked dependencies with uv; the runtime stage holds only the virtualenv,
# migrations, ontology and source configuration, and runs as a non-root user.
FROM python@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PIP_DISABLE_PIP_VERSION_CHECK=1
RUN pip install --no-cache-dir uv==0.13.15
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

# python:3.13-slim-trixie
FROM python@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
# Debian security updates released after the base image (e.g. OpenSSL): the vulnerability scan in ci.yml fails
# on fixable high/critical findings, and pinning package versions would break the build at the next update.
# hadolint ignore=DL3005
RUN apt-get update && apt-get -y upgrade --no-install-recommends && rm -rf /var/lib/apt/lists/*     && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY migrations ./migrations
COPY ontology ./ontology
COPY sources.yaml ./
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PORT=8000
USER 10001
EXPOSE 8000
CMD ["kb", "serve"]
