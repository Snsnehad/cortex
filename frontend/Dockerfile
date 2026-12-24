# Cortex frontend image (TASK-12.01): the React SPA built once, then served as static files by
# an unprivileged Nginx (non-root, port 8080). No Node.js in the runtime image.
#
#   docker build -t cortex-frontend frontend
#   docker run --rm -p 8080:8080 cortex-frontend
#
# Exact versions are pinned; bump them deliberately.
ARG NODE_IMAGE=node:26.13.1-alpine
ARG NGINX_IMAGE=nginxinc/nginx-unprivileged:1.29.3-alpine

FROM ${NODE_IMAGE} AS build
WORKDIR /app
# Dependencies first, from the lockfile only: this layer is reused until they change.
COPY package.json package-lock.json ./
RUN npm ci --no-fund --no-audit
COPY . .
RUN npm run build

FROM ${NGINX_IMAGE} AS runtime
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY security-headers.conf /etc/nginx/security-headers.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1:8080/healthz || exit 1
