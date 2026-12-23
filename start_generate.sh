#!/bin/bash
cd -- "$(dirname -- "$0")" || exit 1
python_bin=python3
if [ -x ./.venv/bin/python ]; then
  python_bin=./.venv/bin/python
fi

if ! "$python_bin" -c 'import json5' >/dev/null 2>&1; then
  printf '%s\n' 'Python cannot import json5. Install requirements.txt in .venv or use a Python with json5 installed.' >&2
  exit 1
fi

if [ "$#" -eq 0 ] && [ ! -s ./initial_setup_marker.kf ]; then
  echo "Not skipping initial setup..."
  ./initial_setup.sh || exit 1
fi
exec "$python_bin" src/generate_jobs_from_json.py "$@"
