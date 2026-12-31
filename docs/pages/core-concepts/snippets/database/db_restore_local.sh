# Stop Hassette first (Ctrl+C, or stop its service)
# Replace v0 with your major version, or use your configured database.path
db=~/.local/share/hassette/v0/hassette.db
if [ -f "$db.set-aside" ]; then
  rm -f "$db" "$db-wal" "$db-shm" &&
    { [ ! -f "$db.set-aside-wal" ] || mv "$db.set-aside-wal" "$db-wal"; } &&
    mv "$db.set-aside" "$db"
else
  echo "No set-aside copy at $db.set-aside"
fi

# Start Hassette again (or start its service)
hassette run
