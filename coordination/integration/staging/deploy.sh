#!/bin/bash
set -euo pipefail
umask 077
cd /opt/minimoi-staging/operators/native43-host2-20261214
root=/opt/minimoi-staging/native43-state
pg=sha256:a1be1c8380f5c8ca80b4ad72f6be191f8a283e0ecb2e9496b1ee67dc0022d0f1
app=minimoi-staging/native43:host2
name=native43-staging
common=(--network none --pids-limit 128 --cpus 0.75 --log-opt max-size=5m --log-opt max-file=2)
host=("${common[@]}" --memory=650m --security-opt no-new-privileges --cap-drop ALL --read-only --tmpfs /tmp:rw,nosuid,nodev,size=100m -v "$root/socket:/socket:ro" -v "$root/host:/state")
case "${1:-}" in
  init)
    mkdir -m 700 "$root"
    mkdir -m 700 "$root/host" "$root/db"
    mkdir -m 755 "$root/socket"
    openssl rand -hex 32 > "$root/admin"
    chown 10043:10043 "$root/host"
    chown 10043:999 "$root/admin"
    chmod 640 "$root/admin"
    chown 999:999 "$root/socket" "$root/db"
    docker run -d --name "$name-db" "${common[@]}" --memory=384m --shm-size=64m \
      -v "$root/db:/var/lib/postgresql" -v "$root/socket:/socket" -v "$root/admin:/bootstrap:ro" \
      -e POSTGRES_PASSWORD_FILE=/bootstrap -e POSTGRES_INITDB_ARGS=--auth-local=scram-sha-256 \
      "$pg" -c listen_addresses='' -c unix_socket_directories=/var/run/postgresql,/socket -c shared_buffers=48MB -c max_connections=32
    ;;
  provision)
    docker run --rm "${host[@]}" -v "$root/admin:/bootstrap:ro" "$app" staging/service.py provision
    ;;
  host-login)
    docker run --rm "${host[@]}" -v "$root/admin:/bootstrap:ro" "$app" staging/service.py host-login
    ;;
  resume)
    docker start "$name-db"
    for attempt in {1..30}; do
      if docker exec "$name-db" pg_isready -h /socket; then break; fi
      sleep 1
    done
    docker exec "$name-db" pg_isready -h /socket
    docker start "$name"
    ;;
  start)
    docker run -d --name "$name" "${host[@]}" "$app"
    ;;
  check)
    test "$(docker inspect "$name" -f '{{.HostConfig.NetworkMode}}')" = none
    docker exec "$name" python staging/check.py "${2:-read}"
    ;;
  stop)
    docker stop "$name" "$name-db"
    ;;
  *) exit 2;;
esac
