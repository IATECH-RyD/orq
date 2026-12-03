# El relé de orq rc. Sin paso de instalación: no hay paquetes, solo lo que trae Bun.
FROM oven/bun:1.4.5-slim

ENV NODE_ENV=production \
    ORQ_RELAY_DATA=/data \
    ORQ_RELAY_PORT=8000

WORKDIR /app
COPY src ./src
COPY web ./web

# La carpeta de datos es del usuario sin privilegios de la imagen (bun). Con ./data montada desde el
# host mandan los permisos del host: ver el README.
RUN mkdir -p /data && chown bun:bun /data
USER bun

EXPOSE 8000
VOLUME ["/data"]

# La imagen slim no trae curl ni wget: la comprobación la hace el propio Bun.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["bun", "-e", "fetch('http://127.0.0.1:' + (process.env.ORQ_RELAY_PORT || 8000) + '/health').then((r) => process.exit(r.ok ? 0 : 1), () => process.exit(1))"]

CMD ["bun", "src/server.ts"]
