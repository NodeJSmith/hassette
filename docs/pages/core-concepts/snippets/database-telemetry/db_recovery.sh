# Docker
docker compose stop hassette
docker compose run --rm --entrypoint rm hassette /data/hassette.db
docker compose start hassette

# Local: stop Hassette first (Ctrl+C, or stop its service)
# Replace v0 with your major version, or use your configured database.path
rm ~/.local/share/hassette/v0/hassette.db
hassette run
