#!/bin/sh
# Wait CHECKPOINT_S seconds (less if the recorder ends first), print the recorder's new log lines, and copy
# the ledger as it stands into checkpoint.sqlite.gz. Sets made=true unless the recorder had already ended.
set -e
if [ -f record.exit ]; then echo "made=false" >> "$GITHUB_OUTPUT"; exit 0; fi
end=$(( $(date +%s) + CHECKPOINT_S ))
while [ ! -f record.exit ] && [ "$(date +%s)" -lt "$end" ]; do sleep 5; done
shown=$(cat record.shown 2>/dev/null || echo 0)
total=$(wc -l < record.log)
tail -n +"$((shown + 1))" record.log | head -n "$((total - shown))"
echo "$total" > record.shown
rm -f checkpoint.sqlite checkpoint.sqlite.gz
python - <<'PY'
import sqlite3
src, dst = sqlite3.connect("segment.sqlite", timeout=60), sqlite3.connect("checkpoint.sqlite")
src.backup(dst, pages=4096, sleep=0.01)   # in small steps, so the recorder is never locked out for long
for t in ("samples", "signals", "positions", "bin_snapshots"):
    print(f"checkpoint: {t} {dst.execute(f'SELECT count(*) FROM {t}').fetchone()[0]}")
print("checkpoint: newest sample", dst.execute("SELECT datetime(max(ts), 'unixepoch') FROM samples").fetchone()[0], "UTC")
PY
gzip -1 checkpoint.sqlite
echo "made=true" >> "$GITHUB_OUTPUT"
