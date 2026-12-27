docker compose stop hassette
docker compose run --rm -v "$PWD/backup:/backup" \
  --entrypoint sh hassette -c "
    cat /backup/hassette-state.db* > /dev/null &&
    cd /data &&
    rm -f hassette-state.db-wal hassette-state.db-shm &&
    cp -v /backup/hassette-state.db* ."
docker compose start hassette
