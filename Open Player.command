#!/bin/bash
# Double-click to open the web player for already-rendered tracks (no rendering).
cd "$(dirname "$0")"
DEST="$HOME/Desktop/rendered_tracks"
# open the browser once the server is up
( sleep 1.5; open "http://localhost:8765/" ) &
python3 flprender.py --serve --dest "$DEST"
