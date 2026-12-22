"""Small HTTP layer shared by sources: cookies, forms, resumable downloads."""
import http.cookiejar
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

USER_AGENT = "arcadia-frontend/1.0"
TIMEOUT = 30


class Session:
    def __init__(self, delay=0):
        self.delay = delay
        self.last = 0.0
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.opener.addheaders = [("User-Agent", USER_AGENT)]

    def open(self, url, data=None, headers=None):
        wait = self.last + self.delay - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.last = time.monotonic()
        if isinstance(data, dict):
            data = urllib.parse.urlencode(data).encode()
        request = urllib.request.Request(url, data=data, headers=headers or {})
        return self.opener.open(request, timeout=TIMEOUT)

    def text(self, url, data=None, headers=None):
        with self.open(url, data, headers) as response:
            return response.read().decode("utf-8", "replace")

    def download(self, url, target, headers=None, progress=None):
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        have = part.stat().st_size if part.exists() else 0
        headers = dict(headers or {})
        if have:
            headers["Range"] = f"bytes={have}-"
        with self.open(url, headers=headers) as response:
            resumed = response.status == 206
            total = int(response.headers.get("Content-Length") or 0) + (have if resumed else 0)
            done = have if resumed else 0
            with open(part, "ab" if resumed else "wb") as out:
                while chunk := response.read(1 << 16):
                    out.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
        part.replace(target)
        return target


def show(done, total):
    mb = done / 1048576
    if total:
        print(f"\r{mb:7.1f} / {total / 1048576:.1f} MB  {done * 100 // total:3d}%", end="", file=sys.stderr)
    else:
        print(f"\r{mb:7.1f} MB", end="", file=sys.stderr)
