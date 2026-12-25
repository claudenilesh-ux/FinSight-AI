# The web image (spec 12b): builds the Angular app, then serves it with nginx.
# Build context: the frontend/ folder.

# Stage 1: build the app.
FROM node:22.24.0-slim AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

# Stage 2: serve the built files. nginx passes /api/ on to the API container.
FROM nginx:1.30.9-alpine
COPY --from=build /app/dist/finsight-web/browser /usr/share/nginx/html
COPY nginx.conf /etc/nginx/nginx.conf
COPY nginx-pages.conf /etc/nginx/pages.conf
# The image's own "nginx" user (101), never root.
USER 101
EXPOSE 8080
CMD ["nginx", "-g", "daemon off;"]
