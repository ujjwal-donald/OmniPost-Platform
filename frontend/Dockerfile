# The web app: build with Node, serve with nginx.
# nginx also forwards /api and /static to the API, so the browser sees one
# origin and the HttpOnly refresh cookie + CSRF cookie work (see vite.config.ts).

FROM node:20-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
# Optional error reporting, baked into the build (empty = off).
ARG VITE_SENTRY_DSN=""
ARG VITE_SENTRY_ENVIRONMENT=""
# The public website (Back to website, Terms, Privacy) and the product name.
ARG VITE_WEBSITE_URL=""
ARG VITE_PRODUCT_NAME=""
ENV VITE_SENTRY_DSN=$VITE_SENTRY_DSN VITE_SENTRY_ENVIRONMENT=$VITE_SENTRY_ENVIRONMENT     VITE_WEBSITE_URL=$VITE_WEBSITE_URL VITE_PRODUCT_NAME=$VITE_PRODUCT_NAME
RUN npm run build

FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY security-headers.conf /etc/nginx/snippets/security-headers.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
