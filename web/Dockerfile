# OpsGraph web — multi-stage build producing a standalone Next.js server.

# 1) deps: install exactly what package-lock.json pins
FROM node:22-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

# 2) build: API_URL is read by next.config.ts here and baked into the
#    /api/* rewrite. Change it with --build-arg, not at runtime.
FROM node:22-alpine AS build
WORKDIR /app
ARG API_URL=http://api:8102
ARG NEXT_PUBLIC_OIDC_ISSUER=http://localhost:8302/realms/opsgraph
ENV API_URL=$API_URL NEXT_PUBLIC_OIDC_ISSUER=$NEXT_PUBLIC_OIDC_ISSUER
ENV NEXT_TELEMETRY_DISABLED=1
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN npm run build

# 3) run: only the standalone output + static assets, as a non-root user
FROM node:22-alpine AS run
WORKDIR /app
ENV NODE_ENV=production
ENV NEXT_TELEMETRY_DISABLED=1
ENV PORT=3102
ENV HOSTNAME=0.0.0.0
COPY --from=build --chown=node:node /app/.next/standalone ./
COPY --from=build --chown=node:node /app/.next/static ./.next/static
COPY --from=build --chown=node:node /app/public ./public
USER node
EXPOSE 3102
CMD ["node", "server.js"]
