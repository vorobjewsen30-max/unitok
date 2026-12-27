#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
if (( EUID != 0 )); then echo 'UNITOK_STATUS=NEED_ROOT'; exit 1; fi
if ! command -v python3 >/dev/null; then
  if [[ " $* " == *" --app-only "* ]]; then echo UNITOK_STATUS=NEED_PYTHON3; exit 1; fi
  command -v apt-get >/dev/null || { echo UNITOK_STATUS=NEED_PYTHON3; exit 1; }
  export DEBIAN_FRONTEND=noninteractive
  (apt-get -qq update && apt-get install -qy --no-install-recommends python3 ca-certificates) >/dev/null 2>&1 || { echo UNITOK_STATUS=NEED_PYTHON3; exit 1; }
fi
exec python3 -I deploy/setup.py "$@"
