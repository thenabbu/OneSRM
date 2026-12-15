"""One urllib fetch for both Helper adapters.

404/410 is an answer -> None. Everything else that fails after the retries is
a HelperError with a short message; adapters turn that into a user-safe
result("error", ...) instead of leaking a traceback into the request path.
The body cap exists so a misbehaving origin cannot balloon the process.
"""
import time
import urllib.error
import urllib.request

UA = "onesrm-helper/1.0 (+https://srm.200871.xyz)"
MAX_BYTES = 8 * 1024 * 1024


class HelperError(Exception):
    """A fetch that the adapter reports as a short user-facing error.

    `stage` is the operational class the log contract emits: "client" when the
    origin answered 4xx (retrying changes nothing), "upstream" when the source
    itself failed (5xx, DNS, timeout, refused). `status` is the HTTP status
    when there was one, 0 otherwise.
    """
    def __init__(self, message, status=0, stage="upstream"):
        super().__init__(message)
        self.status = status
        self.stage = stage


def stream(url, timeout=45.0, chunk=65536, referer=None, ua=UA):
    """Yield a remote file in chunks without holding it in memory."""
    headers = {"User-Agent": ua, "Accept": "*/*"}
    if referer:
        headers["Referer"] = referer
    resp = urllib.request.urlopen(urllib.request.Request(url, headers=headers),
                                  timeout=timeout)
    try:
        while True:
            block = resp.read(chunk)
            if not block:
                return
            yield block
    finally:
        resp.close()


def fetch(url, *, binary=False, timeout=20.0, retries=2, referer=None, ua=UA,
          max_bytes=None):
    headers = {"User-Agent": ua, "Accept": "*/*"}
    cap = max_bytes or MAX_BYTES
    if referer:
        headers["Referer"] = referer
    last = None
    status, stage = 0, "upstream"
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read(cap + 1)
            if len(body) > cap:
                raise HelperError("response larger than %d MB" % (cap // (1024 * 1024)),
                                  stage="upstream")
            return body if binary else body.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                return None
            last, status = e, e.code
            stage = "upstream" if e.code >= 500 else "client"
            if e.code < 500:      # 4xx other than 404/410 is not going to heal
                break
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last, status, stage = e, 0, "upstream"
        if attempt < retries:
            time.sleep(0.5 * (attempt + 1))
    raise HelperError(f"GET {url} failed: {last}", status=status, stage=stage)
