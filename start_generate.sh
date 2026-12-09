#!/bin/bash
cd -- "$(dirname -- "$0")" || exit 1
# TODO: potentially create with venv
source ./.venv/bin/activate

if [ "$#" -eq 0 ] && [ ! -s ./initial_setup_marker.kf ]; then
  echo "Not skipping initial setup..."
  ./initial_setup.sh
fi
exec python src/generate_jobs_from_json.py "$@"
