docker compose stop hassette
docker compose run --rm --entrypoint rm hassette -fv \
  /data/hassette-state.db \
  /data/hassette-state.db-wal \
  /data/hassette-state.db-shm
docker compose start hassette
