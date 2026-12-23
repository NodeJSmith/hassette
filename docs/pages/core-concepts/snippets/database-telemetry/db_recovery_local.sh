# Stop Hassette first (Ctrl+C, or stop its service)
# Replace v0 with your major version, or use your configured database.path
db=~/.local/share/hassette/v0/hassette.db
rm -f "$db" "$db-wal" "$db-shm"

# Start Hassette again (or start its service)
hassette run
