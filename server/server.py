"""Small YouTube-to-MP3 server for mp3.html.

Needs:  python -m pip install "yt-dlp[default]"   plus ffmpeg and deno on PATH
Run:    python server/server.py   then open http://127.0.0.1:8765/mp3.html
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8765"))
MAX_SECONDS = 20 * 60
ROOT = Path(__file__).resolve().parent.parent
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/mp3.html": ("mp3.html", "text/html; charset=utf-8"),
    "/attachment-10.gif": ("attachment-10.gif", "image/gif"),
}
ORIGINS = {
    "https://vilets.eu",
    f"http://127.0.0.1:{PORT}",
    f"http://localhost:{PORT}",
}
slots = threading.BoundedSemaphore(2)

# Set BEHIND_PROXY=1 only when nothing but the proxy (Tailscale Funnel) can connect.
BEHIND_PROXY = os.environ.get("BEHIND_PROXY") == "1"
WINDOW = 3600
PER_VISITOR = 10
EVERYONE = 60
recent = defaultdict(deque)
recent_lock = threading.Lock()


def allowed(visitor):
    """Count a conversion against the hourly limits; False if one is used up."""
    now = time.monotonic()
    with recent_lock:
        for key in list(recent):
            while recent[key] and now - recent[key][0] > WINDOW:
                recent[key].popleft()
            if not recent[key]:
                del recent[key]
        if sum(map(len, recent.values())) >= EVERYONE or len(recent.get(visitor, ())) >= PER_VISITOR:
            return False
        recent[visitor].append(now)
        return True


class UserError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def video_id(link):
    """Return the video ID of a YouTube link, or None. Nothing else is fetched."""
    try:
        parts = urlsplit(link.strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    path = parts.path.strip("/").split("/")
    found = ""
    if host == "youtu.be":
        found = path[0]
    elif host in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"):
        if path[0] == "watch":
            found = parse_qs(parts.query).get("v", [""])[0]
        elif path[0] in ("shorts", "live", "embed") and len(path) > 1:
            found = path[1]
    return found if re.fullmatch(r"[A-Za-z0-9_-]{11}", found) else None


def convert(vid, folder):
    command = [
        sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist",
        "--match-filters", f"!is_live & duration<={MAX_SECONDS}",
        "-f", "bestaudio/best", "-x", "--audio-format", "mp3", "--audio-quality", "0",
        "--windows-filenames", "-o", str(Path(folder) / "%(title).120B.%(ext)s"),
        f"https://www.youtube.com/watch?v={vid}",
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=300)
    except subprocess.TimeoutExpired:
        raise UserError(504, "That took too long. Try a shorter video.")
    if result.returncode:
        print(result.stderr, file=sys.stderr)
        raise UserError(502, "Couldn't convert that video. The server log has the details.")
    files = list(Path(folder).glob("*.mp3"))
    if not files:
        raise UserError(400, "Only finished videos up to 20 minutes long work.")
    return files[0]


class Handler(BaseHTTPRequestHandler):
    timeout = 30  # drop connections that stall

    def visitor(self):
        if BEHIND_PROXY:
            forwarded = self.headers.get("X-Forwarded-For", "")
            return forwarded.split(",")[-1].strip() or "unknown"
        return self.client_address[0]

    def cors(self):
        origin = self.headers.get("Origin")
        if origin in ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Expose-Headers", "Content-Disposition")
            self.send_header("Vary", "Origin")

    def reply(self, status, body, kind):
        self.send_response(status)
        self.cors()
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def fail(self, status, message):
        self.reply(status, json.dumps({"error": message}).encode(), "application/json")

    def do_GET(self):
        page = PAGES.get(urlsplit(self.path).path)
        if not page or not (ROOT / page[0]).is_file():
            return self.fail(404, "Not found.")
        self.reply(200, (ROOT / page[0]).read_bytes(), page[1])

    def do_OPTIONS(self):
        self.reply(204, b"", "text/plain")

    def do_POST(self):
        if self.path != "/api/mp3":
            return self.fail(404, "Not found.")
        if self.headers.get("Origin") not in ORIGINS:
            return self.fail(403, "This site can't use the converter.")
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 4096:
                raise ValueError
            vid = video_id(json.loads(self.rfile.read(size))["url"])
        except (ValueError, KeyError, TypeError, AttributeError):
            vid = None
        if not vid:
            return self.fail(400, "That doesn't look like a YouTube video link.")
        if not slots.acquire(blocking=False):
            return self.fail(429, "Busy right now. Try again in a minute.")
        converting = True
        try:
            if not allowed(self.visitor()):
                raise UserError(429, "Too many conversions this hour. Try again later.")
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
                mp3 = convert(vid, folder)
                slots.release()  # a slow download shouldn't block other visitors
                converting = False
                self.send_mp3(mp3)
        except UserError as error:
            self.fail(error.status, str(error))
        except (ConnectionError, TimeoutError):
            self.close_connection = True  # the visitor left or stalled
        finally:
            if converting:
                slots.release()

    def send_mp3(self, path):
        with path.open("rb") as file:
            self.send_response(200)
            self.cors()
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(path.stat().st_size))
            self.send_header("Content-Disposition",
                             f"attachment; filename*=UTF-8''{quote(path.name)}")
            self.end_headers()
            shutil.copyfileobj(file, self.wfile)


if __name__ == "__main__":
    print(f"Open http://{HOST}:{PORT}/mp3.html", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
