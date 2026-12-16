# syntax=docker/dockerfile:1

# --- Stage 1: build CSS with the Tailwind standalone CLI (no Node) ---
FROM debian:bookworm-slim AS css
ARG TAILWIND_VERSION=v3.4.17
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN set -eu; \
    arch="$(uname -m)"; \
    case "$arch" in \
      x86_64) asset=tailwindcss-linux-x64 ;; \
      aarch64) asset=tailwindcss-linux-arm64 ;; \
      *) echo "unsupported arch $arch" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /usr/local/bin/tailwindcss \
      "https://github.com/tailwindlabs/tailwindcss/releases/download/${TAILWIND_VERSION}/${asset}"; \
    chmod +x /usr/local/bin/tailwindcss
COPY tailwind.config.js ./
COPY static/src ./static/src
COPY templates ./templates
COPY apps ./apps
RUN tailwindcss -c tailwind.config.js -i static/src/input.css -o /out/app.css --minify

# --- Stage 2: application ---
FROM python:3.12-slim AS app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1
RUN groupadd --system app && useradd --system --gid app --create-home app
WORKDIR /app
COPY requirements.txt ./
RUN pip install -r requirements.txt
COPY . .
COPY --from=css /out/app.css static/css/app.css
RUN chmod +x docker/entrypoint.sh \
    && SECRET_KEY=build DATABASE_URL=sqlite:////tmp/build.db REDIS_URL=redis://localhost:6379/0 \
       FIELD_ENCRYPTION_KEY="$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')" ALLOWED_HOSTS=localhost \
       python manage.py collectstatic --noinput \
    && chown -R app:app /app
USER app
EXPOSE 8000
ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3"]
