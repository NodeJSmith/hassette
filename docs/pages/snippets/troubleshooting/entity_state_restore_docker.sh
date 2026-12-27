docker compose stop hassette
docker compose run --rm -v "$PWD/backup:/backup" \
  --entrypoint sh hassette -c "
    ls /backup/hassette-state.db &&
    cd /data &&
    rm -f hassette-state.db-wal hassette-state.db-shm &&
    cp -v /backup/hassette-state.db* ."
docker compose start hassette
