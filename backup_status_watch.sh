#!/bin/bash
cd -- "$(dirname -- "$0")" || exit 1
exec python3 .src/backup_status.py --watch "$@"
