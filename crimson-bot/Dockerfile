# Dockerfile for the Crimsonej AI Engine (Python Flask under gunicorn)
FROM python:3.12-slim

# Set INSTALL_OSINT=true to include the creator-only OSINT tooling
# (sherlock, maigret, theHarvester, amass, chromium, dig/whois/exiftool).
# It adds well over 1 GB, so it is off by default.
ARG INSTALL_OSINT=false

# ffmpeg: audio/video conversion for downloads, voice notes and stickers.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        ffmpeg \
        fonts-dejavu-core \
        fonts-noto-color-emoji \
    && rm -rf /var/lib/apt/lists/*

RUN if [ "$INSTALL_OSINT" = "true" ]; then \
        apt-get update && apt-get install -y --no-install-recommends \
            git unzip chromium chromium-driver bind9-dnsutils whois libimage-exiftool-perl \
        && rm -rf /var/lib/apt/lists/* \
        && curl -fsSL -o /tmp/amass.zip https://github.com/owasp-amass/amass/releases/download/v4.1.0/amass_Linux_amd64.zip \
        && echo "a5cbbccf1b4a7493f36eb7b51beb19c77a8ac044a4edfb2a5f13d6a00601eb29  /tmp/amass.zip" | sha256sum -c - \
        && unzip -p /tmp/amass.zip amass_Linux_amd64/amass > /usr/local/bin/amass \
        && chmod 0755 /usr/local/bin/amass && rm /tmp/amass.zip; \
    fi

# Python deps first for layer caching
WORKDIR /opt/build
COPY crimson-bot/requirements.txt crimson-bot/requirements-osint.txt ./
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt \
    && if [ "$INSTALL_OSINT" = "true" ]; then pip install --no-cache-dir -r requirements-osint.txt; fi

ENV DATA_DIR=/data \
    MEDIA_ROOT=/media \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PUPPETEER_EXECUTABLE_PATH=/usr/bin/chromium \
    CHROME_BIN=/usr/bin/chromium

# The bot keeps JSON state next to its code, so the code runs from the /data
# volume. The image keeps a pristine copy in /opt/app and the entrypoint
# refreshes the code on every start (without touching state), so a rebuild
# actually ships new code instead of reusing the volume's old copy forever.
COPY crimson-bot/ /opt/app/
COPY crimson-bot/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh && mkdir -p /data /media

WORKDIR /data
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["gunicorn", "--config", "gunicorn.conf.py", "bot:app"]
