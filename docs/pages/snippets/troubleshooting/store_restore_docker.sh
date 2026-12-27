docker compose stop hassette
docker compose run --rm -v "$PWD/backup:/backup" \
  --entrypoint sh hassette -c "
    ls /backup/store.db &&
    cd /data/my_app/kitchen/store &&
    rm -f store.db-wal store.db-shm &&
    cp -v /backup/store.db* ."
docker compose start hassette
