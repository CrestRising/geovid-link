#!/bin/zsh
# Double-click to start the live Geovid reader (macOS).
cd "$(dirname "$0")"
if [[ -x .venv/bin/python ]]; then
  exec .venv/bin/python -u geovid.py "$@"
else
  echo "No .venv found - set it up first:"
  echo "  python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"
  read -r "?Press ENTER to close"
fi
