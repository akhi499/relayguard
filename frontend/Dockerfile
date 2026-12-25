FROM node:22-alpine AS build
WORKDIR /src
COPY package*.json ./
RUN npm ci --ignore-scripts
COPY . .
RUN npm run build
FROM alpine:3.25
RUN apk upgrade --no-cache && apk add --no-cache 'nginx>=1.30.7-r0'
COPY nginx-main.conf /etc/nginx/nginx.conf
COPY --from=build /src/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
USER 101:101
CMD ["nginx", "-e", "stderr", "-g", "daemon off;"]
