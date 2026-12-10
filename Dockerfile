# Lead Machine — free-host Docker image (Hugging Face Spaces / Render free, NO credit card)
# Layout expected by the app:
#   /app/lead-stack/                (this repo)
#   /app/google-maps-scraper/google-maps-scraper.exe   (Linux binary, built from source)

FROM golang:1.24-bookworm AS scraper-build
RUN git clone --depth 1 https://github.com/gosom/google-maps-scraper.git /src \
 && cd /src && CGO_ENABLED=0 go build -o /google-maps-scraper.exe .

FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends \
      curl nodejs npm git ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY --from=scraper-build /google-maps-scraper.exe /app/google-maps-scraper/google-maps-scraper.exe
COPY . /app/lead-stack
WORKDIR /app/lead-stack

RUN python -m venv .venv \
 && .venv/bin/pip install -U pip \
 && .venv/bin/pip install -e . \
 && .venv/bin/python -m playwright install --with-deps chromium \
 && npm install lighthouse @playwright/mcp axe-core \
 && chmod +x /app/google-maps-scraper/google-maps-scraper.exe \
 && mkdir -p data/reports

ENV PORT=7860 LEAD_HOST=0.0.0.0
EXPOSE 7860
CMD ["sh", "-c", ".venv/bin/python -m lead_stack.cli serve --host 0.0.0.0 --port ${PORT:-7860}"]
