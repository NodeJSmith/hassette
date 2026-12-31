# Stop Hassette first (Ctrl+C, or stop its service)
# Replace v0 with your major version, or use your configured database.path
db=~/.local/share/hassette/v0/hassette.db
if [ -f "$db.set-aside" ]; then
  rm -f "$db" "$db-wal" "$db-shm"
  if [ -f "$db.set-aside-wal" ]; then mv "$db.set-aside-wal" "$db-wal"; fi
  mv "$db.set-aside" "$db"
fi

# Start Hassette again (or start its service)
hassette run
