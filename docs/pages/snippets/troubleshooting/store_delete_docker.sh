docker compose stop hassette
docker compose run --rm --entrypoint rm hassette -fv \
  /data/my_app/kitchen/store/store.db \
  /data/my_app/kitchen/store/store.db-wal \
  /data/my_app/kitchen/store/store.db-shm
docker compose start hassette
