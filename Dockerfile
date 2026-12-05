# --- stage 1: build the dashboard's React app -------------------------------------------
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# --- stage 2: the Python worker + dashboard API ---------------------------------------------
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=America/New_York \
    # RenderCV downloads its Typst template once; keep that cache on the state volume
    XDG_CACHE_HOME=/app/state/cache

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install .

COPY data ./data
COPY tests/fixtures ./tests/fixtures
COPY --from=web /web/dist ./web/dist

# Run as uid 1000 (usually the first user on Debian) so files written to the
# mounted state/ and output/ folders are owned by you.
RUN useradd --create-home --uid 1000 jobassist \
    && mkdir -p /app/state /app/output \
    && chown -R jobassist:jobassist /app
USER jobassist

ENTRYPOINT ["jobassist"]
CMD ["run"]
