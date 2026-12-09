#!/usr/bin/env bash
set -euo pipefail
export JAVA_HOME=/home/vboxuser/jre11
export PATH=$JAVA_HOME/bin:$PATH
START_DATE="${1:-2026-11-10}"
for job in 01_mz_jsmxb.conf 02_mz_jcmxb.conf 03_zy_jsmxb.conf; do
  echo ">>> Running $job (start_date=$START_DATE)..."
  /home/vboxuser/seatunnel/bin/seatunnel.sh \
    --config "/home/vboxuser/hospital-ops-mini/etl/$job" \
    -m local -i start_date="$START_DATE" -i DB_PASSWORD="${DB_PASSWORD:-change_me}" \
    | grep -E "Total Read Count|Total Write Count|end with state" || true
done
