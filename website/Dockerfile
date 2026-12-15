# The public website: build static HTML with Node, serve it with nginx.
FROM node:22-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
# Built into the pages (visible to anyone): addresses, names, legal details.
ARG SITE_URL
ARG PUBLIC_APP_URL
ARG PUBLIC_API_URL
ARG PUBLIC_PRODUCT_NAME=""
ARG PUBLIC_COMPANY_NAME=""
ARG PUBLIC_COMPANY_ADDRESS=""
ARG PUBLIC_CONTACT_EMAIL=""
ARG PUBLIC_GRIEVANCE_OFFICER=""
ARG PUBLIC_GRIEVANCE_EMAIL=""
ARG PUBLIC_JURISDICTION_CITY=""
ARG PUBLIC_PRICING_NOTE=""
ARG PUBLIC_LEGAL_DRAFT="true"
RUN npm run build

FROM nginx:1.27-alpine
# The image fills ${API_ORIGIN} into the config when it starts.
ENV API_ORIGIN=""
COPY nginx.conf /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
