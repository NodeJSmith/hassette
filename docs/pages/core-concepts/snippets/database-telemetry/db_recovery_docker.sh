docker compose stop hassette
docker compose run --rm --entrypoint rm hassette -f \
  /data/hassette.db /data/hassette.db-wal /data/hassette.db-shm
docker compose start hassette
