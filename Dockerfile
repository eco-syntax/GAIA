# Simple GAIA container build (no baked-in voice). The release/dev image is
# built with ./docker/build.sh, which stages GAIA + the Tau checkout into
# docker/context. This top-level file is a shortcut for `docker build .` when a
# `tau/` checkout sits next to it (it is gitignored).
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# Stage the Tau checkout beside GAIA so pyproject's "../tau" source resolves.
COPY tau /tau
COPY . /app
WORKDIR /app
RUN uv sync --no-dev && uv cache clean

ENV GAIA_SANDBOX=docker \
    GAIA_WORKSPACE=/workspace \
    HOME=/home/gaia \
    PATH=/app/.venv/bin:$PATH

RUN useradd --create-home --shell /bin/bash gaia \
    && mkdir -p /workspace /home/gaia/.gaia \
    && chown -R gaia:gaia /workspace /home/gaia /app /tau
USER gaia
VOLUME /workspace /home/gaia/.gaia

CMD ["/app/.venv/bin/python", "-m", "gaia"]
