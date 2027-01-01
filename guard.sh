#!/usr/bin/env bash
cd "$(dirname "$0")"
python3 guard.py -- app.py --no-browser "$@"
