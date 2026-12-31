docker compose stop hassette
docker compose run --rm --entrypoint sh hassette -c '
  cd /data && test -f hassette.db.set-aside || exit 1
  rm -f hassette.db hassette.db-wal hassette.db-shm
  if [ -f hassette.db.set-aside-wal ]; then mv hassette.db.set-aside-wal hassette.db-wal; fi
  mv hassette.db.set-aside hassette.db'
docker compose start hassette
