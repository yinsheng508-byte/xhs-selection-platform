FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONUNBUFFERED=1 UV_LINK_MODE=copy PLAYWRIGHT_BROWSERS_PATH=/opt/browsers
# Headed Chromium needs a writable XDG config/cache dir (compose runs the app with a
# read-only root FS); pointing these at the tmpfs /tmp prevents the crashpad SIGTRAP.
ENV XDG_CONFIG_HOME=/tmp/.chromium XDG_CACHE_HOME=/tmp/.chromium
RUN pip install --no-cache-dir uv==0.11.13
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project --group browser --group datasets && .venv/bin/playwright install --with-deps chromium && rm -rf /root/.cache /var/lib/apt/lists/*
# Headless-shell exposes a `HeadlessChrome` UA/brand that the platform flags; a full
# headed Chromium under Xvfb carries a plain `Chrome/xxx` fingerprint instead.
RUN apt-get update && apt-get install -y --no-install-recommends xvfb xauth && rm -rf /var/lib/apt/lists/*
COPY src ./src
RUN uv sync --locked --no-dev --group browser --group datasets && rm -rf /root/.cache
COPY migrations ./migrations
COPY alembic.ini ./
COPY deploy/workbench/heartbeat.py /app/heartbeat.py
COPY deploy/workbench/initialize.py /app/initialize.py
RUN useradd --create-home --uid 10001 workbench && mkdir -p /app/data && chown workbench:workbench /app/data && chmod -R a+rX /opt/browsers
ARG RELEASE_SHA=unknown
LABEL org.opencontainers.image.revision=$RELEASE_SHA
ENV XHS_RELEASE_SHA=$RELEASE_SHA
USER workbench
CMD [".venv/bin/python", "-m", "uvicorn", "xhs_platform.core.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "18000", "--proxy-headers", "--forwarded-allow-ips", "*"]
