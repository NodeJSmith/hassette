# Replace /data with your database's folder if you configured database.path
docker compose stop hassette
docker compose run --rm --entrypoint sh hassette -ec '
  cd /data
  [ -f hassette.db.set-aside ] || { echo "No set-aside copy in /data"; exit 1; }
  rm -f hassette.db hassette.db-wal hassette.db-shm
  if [ -f hassette.db.set-aside-wal ]; then mv hassette.db.set-aside-wal hassette.db-wal; fi
  mv hassette.db.set-aside hassette.db'
docker compose start hassette
