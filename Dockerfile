FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    DEBIAN_FRONTEND=noninteractive \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    DISPLAY=:99 \
    BROWSER_ENGINE=nodriver \
    BROWSER_HEADLESS=true \
    BROWSER_EXECUTABLE_PATH=/usr/bin/chromium

RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium \
    chromium-driver \
    xvfb \
    fonts-noto-cjk \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/ticket-bot

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY model ./model

RUN pip install --upgrade pip && \
    pip install .

RUN playwright install chromium

ENTRYPOINT ["ticket-bot"]
CMD ["--help"]
