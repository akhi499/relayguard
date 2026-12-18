#!/usr/bin/env bash
set -euo pipefail
work=$(mktemp -d)
for service in proxy-api control-plane-ui; do
  image=$(docker inspect --format '{{.Config.Image}}' "$(docker compose ps -q "$service")")
  test -n "$image"
  docker image save "$image" > "$work/$service.tar"
  docker run --rm --cap-drop=ALL --security-opt=no-new-privileges \
    --user "$(id -u):$(id -g)" --env HOME=/tmp --env TRIVY_CACHE_DIR=/tmp/trivy \
    -v "$work:/images:ro" aquasec/trivy:0.77.0 image \
    --input "/images/$service.tar" --scanners vuln --ignore-unfixed \
    --severity HIGH,CRITICAL --exit-code 1
done
