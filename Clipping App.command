#!/bin/bash
# Double-click in Finder to open the clipping app in your browser.
cd "$(dirname "$0")"
exec .venv/bin/python -m pipeline.app
