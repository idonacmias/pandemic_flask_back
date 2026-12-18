# The whole game in one container: the frontend's pages at /, this server at
# /api (lib/serve_front.py). Render builds it from this repository; the
# frontend's code is fetched from its own repository (public) at FRONT_REF.
#
#   docker build -t pandemic . && docker run -p 5000:5000 -e DATABASE_URL=... pandemic

# 1. The frontend, built for /api
FROM node:22-slim AS front
ARG FRONT_REPO=https://github.com/idonacmias/pandemic_flask_front.git
ARG FRONT_REF=master
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 --branch "$FRONT_REF" "$FRONT_REPO" /front
WORKDIR /front
RUN npm ci --no-audit --no-fund && VITE_SERVER_URL=/api npx vite build --outDir /front-build

# 2. The server
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY . .
COPY --from=front /front-build /app/front-build
ENV STATIC_DIR=/app/front-build PATH="/app/.venv/bin:$PATH" PORT=5000
EXPOSE 5000
CMD ["gunicorn", "-c", "gunicorn.conf.py", "app:app"]
