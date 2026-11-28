# Dockerfile for the Crimsonej WhatsApp Bridge (Node.js + Baileys)
# Baileys talks to WhatsApp over a websocket: no browser/Chromium is needed.
FROM node:20-bookworm-slim

# ffmpeg is used to turn videos/GIFs into animated stickers.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY whatsapp-bridge/package.json whatsapp-bridge/package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund

# Code lives in the image (so rebuilds actually ship new code); only the
# WhatsApp login lives on the persistent /data volume.
COPY whatsapp-bridge/*.js ./

ENV NODE_ENV=production \
    PORT=7860 \
    DATA_DIR=/data \
    AUTH_DIR=/data/auth_info_baileys \
    MEDIA_ROOT=/media

RUN mkdir -p /data /media
EXPOSE 7860

CMD ["node", "bridge.js"]
