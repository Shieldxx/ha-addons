#!/usr/bin/env python3
"""Game Studio: one private page in the Home Assistant sidebar.

The page is not part of the app. It is sent in through Home Assistant: an administrator (or a script holding an
administrator's token) calls the action hassio.app_stdin with

    {"kind": "page", "v": 1, "built": "<ISO time>", "sha256": "<of the page>", "gz_b64": "<gzip, base64>"}

and the Supervisor writes that JSON to this program's standard input. A page that does not match its checksum,
is too large or is not an HTML document is refused, and the page already stored stays.

The page is served on the ingress port to the Supervisor only (172.30.32.2), so it is reachable only through
Home Assistant and behind its login. No port is published. The page is served sandboxed: its scripts run in an
origin of their own, so they cannot read Home Assistant's storage or cookies, and they cannot fetch anything.
The sandbox does not stop a page from navigating away or opening a link, so a hostile page could still carry
its own content out. Only an administrator can send a page.

Standard library only.
"""
import base64
import hashlib
import http.server
import json
import os
import signal
import sys
import threading
import time
import zlib

PORT = int(os.environ.get("PAGE_PORT", "8099"))
# Inside the container the app listens on every interface; only the Supervisor is let in (ALLOW).
# A check on a desktop sets PAGE_BIND=127.0.0.1, so no firewall asks about it.
BIND = os.environ.get("PAGE_BIND", "0.0.0.0")
ALLOW = {a.strip() for a in os.environ.get("PAGE_ALLOW", "172.30.32.2").split(",") if a.strip()}
DATA = os.environ.get("PAGE_DATA", "/data")
PAGE = os.path.join(DATA, "page", "index.html")
META = os.path.join(DATA, "page", "meta.json")
MAX_MESSAGE = 4 * 1024 * 1024       # one message on standard input
MAX_PAGE = 3 * 1024 * 1024          # the page after unpacking
# seconds; a message that stops halfway is dropped when the next one starts
UNFINISHED_AFTER = float(os.environ.get("PAGE_UNFINISHED_AFTER", "10"))

CSP = ("default-src 'none'; style-src 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src https://fonts.gstatic.com; script-src 'unsafe-inline'; img-src data:; "
       "base-uri 'none'; form-action 'none'; "
       "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox")

EMPTY = (b"<!doctype html><html lang=\"en\"><meta charset=\"utf-8\">"
         b"<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><title>Game Studio</title>"
         b"<body style=\"font:16px/1.5 system-ui,sans-serif;margin:2rem;color:#ddd;background:#111\">"
         b"<h1 style=\"font-size:1.2rem\">No page yet</h1>"
         b"<p>This app shows a page that another machine sends in through Home Assistant. "
         b"Nothing has arrived since it was installed.</p></body></html>")

# How every message of ours begins. It cannot occur inside one: the packed page is base64, the rest is plain.
START = '{"kind"'

lock = threading.Lock()


def log(text):
    print("[game-studio] " + text, flush=True)


# ---------- taking a page in ----------

def accept(msg):
    """Store the page of one message. Returns a short reason when it is refused."""
    if not isinstance(msg, dict) or msg.get("kind") != "page":
        return "not a page message"
    packed = msg.get("gz_b64")
    if not isinstance(packed, str) or not packed:
        return "no page in the message"
    try:
        unpack = zlib.decompressobj(31)                      # gzip container
        raw = unpack.decompress(base64.b64decode(packed, validate=True), MAX_PAGE + 1)
    except (ValueError, zlib.error):
        return "the page could not be unpacked"
    if len(raw) > MAX_PAGE or unpack.unconsumed_tail:
        return "the page is too large"
    if not unpack.eof:
        return "the page is cut off"
    digest = hashlib.sha256(raw).hexdigest()
    if digest != msg.get("sha256"):
        return "the checksum does not match"
    if not raw[:256].lstrip().lower().startswith(b"<!doctype html"):
        return "not an HTML document"
    built = msg.get("built")
    built = built if isinstance(built, str) and len(built) <= 40 and all(c in "0123456789T:+-Z." for c in built) else ""
    meta = {"received": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "built": built,
            "sha256": digest, "bytes": len(raw)}
    try:
        with lock:
            os.makedirs(os.path.dirname(PAGE), exist_ok=True)
            for path, data in ((PAGE, raw), (META, json.dumps(meta).encode("utf-8"))):
                with open(path + ".tmp", "wb") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(path + ".tmp", path)
    except OSError as exc:                                   # a full disk: the page that was stored before stays
        return "the page could not be stored (%s)" % type(exc).__name__
    log("page accepted sha=%s bytes=%d built=%s" % (digest[:12], len(raw), built or "unknown"))
    return None


def drain(text):
    """Take every complete JSON value off the front of text. Returns what is left (an unfinished value)."""
    decoder = json.JSONDecoder()
    while True:
        text = text.lstrip()
        if not text:
            return ""
        if text[0] != "{":                                   # not ours: skip to the next line or the next object
            cut = min([i for i in (text.find("\n"), text.find("{")) if i >= 0] or [len(text)])
            text = text[cut:] if cut else text[1:]
            continue
        try:
            msg, used = decoder.raw_decode(text)
        except ValueError:
            later = text.rfind(START, 1)                     # a newer message began behind a broken one
            if later > 0:
                log("refused: a message that stopped halfway")
                text = text[later:]
                continue
            end = text.find("\n")
            if end < 0:
                return text                                  # may still be on its way
            log("refused: a message that is not valid JSON")
            text = text[end + 1:]
            continue
        text = text[used:]
        why = accept(msg)
        if why:
            log("refused: " + why)


def read_messages():
    fd = sys.stdin.fileno()
    pending, last = "", 0.0
    while True:
        try:
            chunk = os.read(fd, 65536)
        except OSError:
            chunk = b""
        if not chunk:                                        # standard input is closed: keep serving what we have
            time.sleep(30)
            continue
        now = time.monotonic()
        if pending and now - last > UNFINISHED_AFTER:
            log("refused: a message that stopped halfway")
            pending = ""
        last = now
        pending += chunk.decode("utf-8", errors="replace")
        if len(pending) > MAX_MESSAGE:
            log("refused: a message that is too large")
            pending = ""
            continue
        try:
            pending = drain(pending)
        except Exception as exc:                             # never let one bad message stop the reader
            log("refused: %s" % type(exc).__name__)
            pending = ""


# ---------- serving it ----------

class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "GameStudio"
    sys_version = ""
    timeout = 15                                             # a client that sends nothing does not hold a thread

    def log_message(self, fmt, *args):
        pass

    def answer(self, code, body, kind):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def serve(self):
        if self.client_address[0] not in ALLOW:
            return self.answer(403, b"Only Home Assistant may connect.\n", "text/plain; charset=utf-8")
        path = self.path.split("?", 1)[0].split("#", 1)[0]
        if path in ("/", "/index.html"):
            with lock:
                try:
                    with open(PAGE, "rb") as f:
                        body = f.read()
                except OSError:
                    body = EMPTY
            return self.answer(200, body, "text/html; charset=utf-8")
        if path == "/meta.json":
            with lock:
                try:
                    with open(META, "rb") as f:
                        body = f.read()
                except OSError:
                    body = b"{}"
            return self.answer(200, body, "application/json")
        return self.answer(404, b"Not here.\n", "text/plain; charset=utf-8")

    do_GET = serve
    do_HEAD = serve


def main():
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    threading.Thread(target=read_messages, daemon=True).start()
    httpd = http.server.ThreadingHTTPServer((BIND, PORT), Handler)
    log("serving on port %d for %s; page %s" % (PORT, ", ".join(sorted(ALLOW)),
                                               "present" if os.path.exists(PAGE) else "not received yet"))
    httpd.serve_forever()


if __name__ == "__main__":
    main()
