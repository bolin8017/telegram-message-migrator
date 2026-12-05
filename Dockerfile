# Stage 1: Build the React SPA
FROM node:22-slim AS frontend-builder

WORKDIR /build/frontend

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund

COPY frontend/ ./
RUN npm run build
# Vite outputs to ../app/static/dist → /build/app/static/dist

# Stage 2: Install Python dependencies
FROM python:3.12-slim AS python-builder

# uv is only used here, to turn uv.lock into a hash-pinned requirements file.
# The tag is pinned so that Dependabot's docker updates can propose new ones.
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv

WORKDIR /build

# Dependencies first: exactly the versions in uv.lock, verified by hash.
# --locked fails the build if uv.lock no longer matches pyproject.toml.
COPY pyproject.toml uv.lock README.md ./
RUN uv export --locked --no-dev --no-emit-project -o requirements.txt \
    && pip install --no-cache-dir --prefix=/install --require-hashes -r requirements.txt

# Then the application itself, without resolving anything again.
COPY app/ app/
RUN pip install --no-cache-dir --prefix=/install --no-deps .

# Stage 3: Production runtime
FROM python:3.12-slim

RUN groupadd --system app && useradd --system --gid app --create-home app

WORKDIR /app

# Copy installed Python packages
COPY --from=python-builder /install /usr/local

# Copy application code
COPY app/ app/

# Copy frontend build output
COPY --from=frontend-builder /build/app/static/dist/ app/static/dist/

# Create data directories and set ownership
RUN mkdir -p /data/sessions /data/logs && chown -R app:app /data

ENV PYTHONUNBUFFERED=1
ENV SESSION_DIR=/data/sessions
ENV DB_PATH=/data/data.db

USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
