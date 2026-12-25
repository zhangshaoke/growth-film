#!/usr/bin/env bash
# Throwaway MariaDB over a copy of the QuMagie database.
#
#   qumagie_db.sh start | stop | status | sql   (sql reads statements from stdin)
#
# db-orig is only ever read by cp. The container mounts db-work read-only and copies it into a
# tmpfs, so the server never writes to either folder and leaves no volume behind. It has no
# network at all: clients go through `docker exec` and the unix socket.
set -euo pipefail

NAME=growth-film-qumagie-db
IMAGE="${GF_DB_IMAGE:-mariadb:10.11}"
GF_DATA="${GF_DATA:-$HOME/Movies/growth-film}"
ORIG="$GF_DATA/qumagie/db-orig"
WORK="$GF_DATA/qumagie/db-work"

exists() { docker container inspect "$NAME" >/dev/null 2>&1; }
ping_db() { docker exec "$NAME" mariadb -N -e 'SELECT 1' s01 >/dev/null 2>&1; }

start() {
  if exists; then
    if ping_db; then echo "already running"; return; fi
    echo "container $NAME exists but does not answer; run stop first" >&2; exit 1
  fi
  if [ ! -f "$WORK/.copy-complete" ]; then
    rm -rf "$WORK"
    cp -Rp "$ORIG" "$WORK"
    touch "$WORK/.copy-complete"
  fi
  docker run -d --rm --pull never --name "$NAME" --network none \
    --mount "type=bind,src=$WORK,dst=/src,readonly" \
    --tmpfs /var/lib/mysql:rw,size=2g \
    --entrypoint bash "$IMAGE" -c '
      set -e
      cp -R /src/. /var/lib/mysql/
      chown -R mysql:mysql /var/lib/mysql
      exec mariadbd --user=mysql --skip-networking --skip-grant-tables \
        --event-scheduler=DISABLED --read-only --innodb-buffer-pool-size=512M' >/dev/null
  for _ in $(seq 60); do
    if ping_db; then echo "ready"; return; fi
    exists || { echo "server exited during start" >&2; exit 1; }
    sleep 1
  done
  docker logs --tail 40 "$NAME" >&2
  echo "server not ready after 60s" >&2; exit 1
}

stop() {
  if exists; then docker rm -f -v "$NAME" >/dev/null; echo "removed"; else echo "not running"; fi
}

case "${1:-}" in
  start) start ;;
  stop) stop ;;
  status) if exists && ping_db; then echo running; else echo stopped; fi ;;
  sql) docker exec -i "$NAME" mariadb --default-character-set=utf8mb4 -N --batch --raw --quick s01 ;;
  *) echo "usage: $0 start|stop|status|sql" >&2; exit 2 ;;
esac
