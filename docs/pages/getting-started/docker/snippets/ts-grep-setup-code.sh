docker compose restart hassette
docker compose logs --since 1m hassette | grep -A 2 "setup code"
