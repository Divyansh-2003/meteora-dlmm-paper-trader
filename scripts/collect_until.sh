#!/usr/bin/env bash
# Run the read-only live paper trader until a wall-clock time, restarting it if it ever exits early.
# usage: [RUN=name] [BOOKS=default|research|all] scripts/collect_until.sh "2026-12-15 10:00 IST" [db path]
set -u
END=$(date -d "$1" +%s)
DB=${2:-paper.sqlite}
cd "$(dirname "$0")/.."
while :; do
  LEFT=$(( END - $(date +%s) ))
  [ "$LEFT" -le 0 ] && break
  echo "[$(date -u +%FT%TZ)] starting collector, $LEFT s left"
  python3 -m dlmm_paper --books "${BOOKS:-default}" --db "$DB" live --run "${RUN:-live}" --poll 15 --minutes "$(python3 -c "print($LEFT/60)")" \
    --json "${DB%.sqlite}_summary.json" --csv "${DB%.sqlite}"
  sleep 5
done
