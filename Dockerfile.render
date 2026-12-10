# Lead Machine — SLIM cloud image for Render free tier (no card).
# Skips Playwright/Lighthouse (too heavy for 512 MB free RAM).
# Still runs: web UI, Maps scraper, verification, CSV/XLSX export.
# Per-lead PDF/screenshot audits degrade gracefully; laptop remains full-power master.

FROM golang:1.27-bookworm AS scraper-build
RUN git clone --depth 1 https://github.com/gosom/google-maps-scraper.git /src \
 && cd /src && CGO_ENABLED=0 go build -o /google-maps-scraper.exe .

FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY --from=scraper-build /google-maps-scraper.exe /app/google-maps-scraper/google-maps-scraper.exe
COPY . /app/lead-stack
WORKDIR /app/lead-stack
RUN chmod +x /app/google-maps-scraper/google-maps-scraper.exe

RUN python -m venv .venv \
 && .venv/bin/pip install -U pip \
 && .venv/bin/pip install -e . \
 && mkdir -p data/reports

ENV PORT=10000 LEAD_HOST=0.0.0.0
EXPOSE 10000
CMD ["sh", "-c", ".venv/bin/python -m lead_stack.cli serve --host 0.0.0.0 --port ${PORT:-10000}"]
