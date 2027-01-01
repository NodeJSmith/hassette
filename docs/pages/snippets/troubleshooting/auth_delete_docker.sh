docker compose stop hassette
docker compose run --rm --entrypoint rm hassette -fv \
  /data/hassette-auth.db \
  /data/hassette-auth.db-wal \
  /data/hassette-auth.db-shm
docker compose start hassette
