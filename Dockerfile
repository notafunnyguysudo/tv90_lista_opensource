# TV90 em um container: site + ponte do controle remoto pelo celular.
#   docker compose up -d --build     ->   http://IP-DO-COMPUTADOR:8090
FROM node:22-alpine

WORKDIR /app/servidor
COPY servidor/package.json servidor/package-lock.json ./
RUN npm ci --omit=dev && npm cache clean --force

WORKDIR /app
COPY . .

# /data guarda as TVs pareadas (o código da TV continua o mesmo após reiniciar)
RUN mkdir -p /data && chown node:node /data
ENV NODE_ENV=production PORT=8090 SITE_DIR=/app DATA_FILE=/data/salas.json
VOLUME /data
EXPOSE 8090
USER node

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD wget -q -O /dev/null "http://127.0.0.1:$PORT/qr" || exit 1

CMD ["node", "servidor/server.js"]
