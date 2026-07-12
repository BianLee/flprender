"""Localhost web player: serves the destination folder with per-folder
favorites/dislikes and subfolder navigation."""

import http.server
import json
import threading
import time
import urllib.parse
from pathlib import Path

PAGE = Path(__file__).parent / "player.html"
AUDIO_EXTS = (".mp3", ".wav", ".flac", ".ogg")
FAV_FILE = "favorites.txt"
DIS_FILE = "dislikes.txt"


class PlayerHandler(http.server.SimpleHTTPRequestHandler):
    dest = None
    marks_lock = threading.Lock()

    def log_message(self, *a):
        pass

    def resolve_dir(self, dir_param):
        rel = Path(urllib.parse.unquote(dir_param or ""))
        if rel.is_absolute() or ".." in rel.parts:
            return None
        p = Path(self.dest) / rel
        return p if p.is_dir() else None

    def read_marks(self, folder, fname):
        f = folder / fname
        if not f.exists():
            return set()
        return {line.strip() for line in f.read_text().splitlines() if line.strip()}

    def write_marks(self, folder, fname, marks):
        (folder / fname).write_text(
            "\n".join(sorted(marks)) + "\n" if marks else "")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path not in ("/fav", "/dislike"):
            self.send_error(404)
            return
        q = urllib.parse.parse_qs(parsed.query)
        name = q.get("name", [""])[0]
        folder = self.resolve_dir(q.get("dir", [""])[0])
        if not name or "/" in name or folder is None:
            self.send_error(400)
            return
        with self.marks_lock:
            favs = self.read_marks(folder, FAV_FILE)
            dis = self.read_marks(folder, DIS_FILE)
            if parsed.path == "/fav":
                if name in favs:
                    favs.discard(name)
                else:
                    favs.add(name)
                    dis.discard(name)
            else:
                if name in dis:
                    dis.discard(name)
                else:
                    dis.add(name)
                    favs.discard(name)
            self.write_marks(folder, FAV_FILE, favs)
            self.write_marks(folder, DIS_FILE, dis)
        self.send_json({"fav": name in favs, "dislike": name in dis})

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/":
            body = PAGE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/list":
            q = urllib.parse.parse_qs(parsed.query)
            folder = self.resolve_dir(q.get("dir", [""])[0])
            if folder is None:
                self.send_error(400)
                return
            favs = self.read_marks(folder, FAV_FILE)
            dis = self.read_marks(folder, DIS_FILE)
            dirs, files = [], []
            for p in sorted(folder.iterdir()):
                if p.name.startswith("."):
                    continue
                if p.is_dir():
                    dirs.append(p.name)
                elif p.suffix.lower() in AUDIO_EXTS and p.is_file():
                    st = p.stat()
                    files.append({"name": p.name, "mtime": st.st_mtime,
                                  "fav": p.name in favs,
                                  "dislike": p.name in dis,
                                  "time": time.strftime("%b %-d, %Y, %-I:%M %p",
                                                        time.localtime(st.st_mtime))})
            files.sort(key=lambda f: f["mtime"])
            self.send_json({"dirs": dirs, "files": files})
        elif path.startswith("/f/"):
            rel = Path(urllib.parse.unquote(path[3:]))
            if rel.is_absolute() or ".." in rel.parts:
                self.send_error(404)
                return
            f = Path(self.dest) / rel
            if not f.is_file() or f.suffix.lower() not in AUDIO_EXTS:
                self.send_error(404)
                return
            self.serve_file(f)
        else:
            self.send_error(404)

    def send_json(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def serve_file(self, f):
        """Serve with Range support so <audio> can seek."""
        size = f.stat().st_size
        ctype = {"mp3": "audio/mpeg", "wav": "audio/wav",
                 "flac": "audio/flac", "ogg": "audio/ogg"}[f.suffix.lstrip(".").lower()]
        start, end = 0, size - 1
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            try:
                s, _, e = rng[6:].partition("-")
                start = int(s) if s else max(0, size - int(e))
                if s and e:
                    end = min(int(e), size - 1)
            except ValueError:
                pass
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        length = end - start + 1
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.end_headers()
        with open(f, "rb") as fh:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fh.read(min(65536, remaining))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    return
                remaining -= len(chunk)


def start_player(dest, port):
    """Serve the dest folder's audio on localhost. Returns the URL (or None)."""
    PlayerHandler.dest = str(dest)
    for p in range(port, port + 10):
        try:
            server = http.server.ThreadingHTTPServer(("127.0.0.1", p), PlayerHandler)
        except OSError:
            continue
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return f"http://localhost:{p}/"
    return None
