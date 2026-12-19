"""Low-level client for gemini.google.com.

It replays an authenticated session (Google cookies) against the internal
``StreamGenerate`` endpoint, with no browser automation and no third-party
dependency: only the Python standard library is used.

Usage:
    python -m gemini_web.client                      # interactive mode
    python -m gemini_web.client "Hello there"        # one-shot request
    python -m gemini_web.client --new                # start a new conversation
    python -m gemini_web.client --import-har dump.har

Interactive commands: /new, /id, /help, /quit.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from . import cookies as cookie_import
from .config import DEFAULT_COOKIES, ROTATE_MARKER, ROTATE_MIN_INTERVAL

BASE_URL = "https://gemini.google.com"
APP_URL = BASE_URL + "/app"
STREAM_URL = (
    BASE_URL
    + "/_/BardChatUi/data/assistant.lamda.BardFrontendService/StreamGenerate"
)
ROTATE_URL = "https://accounts.google.com/RotateCookies"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64; rv:159.0) Gecko/20100101 Firefox/159.0"
)


class GeminiError(Exception):
    """Error on the Gemini side (session, network, unexpected response)."""


class AuthError(GeminiError):
    """Expired cookies or token: an automatic recovery may help."""


class TransientError(GeminiError):
    """Temporary network or server failure: retrying may succeed."""


def load_cookie_header(path: Path) -> str:
    """Read the Cookie header from a file (a single line)."""
    if not path.exists():
        raise GeminiError(
            f"Cookie file not found: {path}\n"
            "Create it with the 'Cookie' header of a gemini.google.com request, "
            "or use --import-har."
        )
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise GeminiError(f"The cookie file is empty: {path}")
    # Tolerate a "Cookie: value" prefix.
    if text.lower().startswith("cookie:"):
        text = text.split(":", 1)[1].strip()
    # Fold any line break into a single header line.
    return " ".join(text.split())


def import_cookies_from_har(har_path: Path) -> str:
    """Extract the Cookie header from a gemini.google.com request in a HAR file."""
    try:
        har = json.loads(har_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GeminiError(f"Could not read the HAR file: {exc}")

    entries = har.get("log", {}).get("entries", [])
    best = None
    for entry in entries:
        request = entry.get("request", {})
        url = request.get("url", "")
        if "gemini.google.com" not in url:
            continue
        for header in request.get("headers", []):
            if header.get("name", "").lower() == "cookie":
                value = header.get("value", "")
                # Prefer an authenticated request (contains __Secure-1PSID).
                if "__Secure-1PSID=" in value:
                    best = value
                    break
                if best is None:
                    best = value
        if best and "__Secure-1PSID=" in best:
            break

    if not best:
        raise GeminiError("No gemini.google.com cookie found in the HAR file.")
    return best


class GeminiChat:
    """A chat session with Gemini."""

    def __init__(
        self,
        cookie_header: str,
        language: str = "en",
        timeout: float = 180,
        cookie_path: Path | None = None,
    ):
        self.cookie_header = cookie_header
        self.language = language
        self.timeout = timeout
        self.cookie_path = Path(cookie_path) if cookie_path else None
        self.at = None
        self.build_label = None
        self.session_id = None
        self.reqid = 200000
        self.cid = ""
        self.rid = ""
        self.auto_rotate = True

    # ------------------------------------------------------------------ HTTP

    def _headers(self, extra=None):
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "Cookie": self.cookie_header,
            "Origin": BASE_URL,
            "Referer": BASE_URL + "/",
            "Sec-GPC": "1",
        }
        if extra:
            headers.update(extra)
        return headers

    def refresh_tokens(self):
        """Fetch a fresh 'at' token, f.sid and build label from the /app page."""
        request = urllib.request.Request(APP_URL, headers=self._headers())
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                html = response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if exc.code in (400, 401, 403):
                raise AuthError(
                    f"Session refused (HTTP {exc.code}): cookies or token expired."
                ) from exc
            raise GeminiError(
                f"Could not load {APP_URL} (HTTP {exc.code})."
            ) from exc
        except urllib.error.URLError as exc:
            raise GeminiError(f"Network error: {exc.reason}") from exc

        def grab(key):
            match = re.search(r'"%s":"(.*?)"' % re.escape(key), html)
            return match.group(1) if match else None

        self.at = grab("SNlM0e")
        self.build_label = grab("cfb2h")
        self.session_id = grab("FdrFJe")

        if not self.at:
            raise AuthError(
                "Access token (SNlM0e) not found. "
                "The session is signed out: import the cookies from the browser."
            )

    # --------------------------------------------------------------- cookies

    def _save_cookie_header(self):
        if not self.cookie_path:
            return
        try:
            cookie_import.write_private_file(
                self.cookie_path, self.cookie_header + "\n"
            )
        except OSError:
            pass

    def set_cookie(self, name: str, value: str):
        """Replace one cookie in the header and persist it to disk."""
        updated = False
        parts = []
        for item in self.cookie_header.split("; "):
            if "=" not in item:
                continue
            key = item.split("=", 1)[0]
            if key == name:
                parts.append(f"{name}={value}")
                updated = True
            else:
                parts.append(item)
        if not updated:
            parts.append(f"{name}={value}")
        self.cookie_header = "; ".join(parts)
        self._save_cookie_header()

    def reload_cookies_from_browser(self) -> bool:
        """Re-import the cookies from the browser. Rewrites cookies.txt."""
        try:
            header, _count, _db = cookie_import.fetch_and_save(
                self.cookie_path or DEFAULT_COOKIES, quiet=True
            )
        except cookie_import.CookieError:
            return False
        self.cookie_header = header
        return True

    def rotate_cookies(self, force: bool = False) -> bool:
        """Refresh __Secure-1PSIDTS through RotateCookies (best effort)."""
        if not force:
            try:
                last = float(ROTATE_MARKER.read_text().strip())
                if time.time() - last < ROTATE_MIN_INTERVAL:
                    return False
            except (OSError, ValueError):
                pass

        request = urllib.request.Request(
            ROTATE_URL,
            data=b'[000,"-0000000000000000000"]',
            headers={
                "User-Agent": USER_AGENT,
                "Content-Type": "application/json",
                "Origin": "https://accounts.google.com",
                "Cookie": self.cookie_header,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                set_cookies = response.headers.get_all("Set-Cookie") or []
        except (urllib.error.HTTPError, urllib.error.URLError, OSError):
            return False

        updated = False
        for raw in set_cookies:
            pair = raw.split(";", 1)[0]
            if "=" not in pair:
                continue
            name, value = pair.split("=", 1)
            if name in ("__Secure-1PSIDTS", "__Secure-3PSIDTS"):
                self.set_cookie(name, value)
                updated = True

        if updated:
            try:
                ROTATE_MARKER.parent.mkdir(parents=True, exist_ok=True)
                ROTATE_MARKER.write_text(str(int(time.time())), encoding="utf-8")
            except OSError:
                pass
        return updated

    def recover(self) -> bool:
        """Recover cookies and tokens after an expired session."""
        from_browser = False
        try:
            from_browser = self.reload_cookies_from_browser()
        except Exception:
            from_browser = False
        self.refresh_tokens()
        if self.auto_rotate:
            self.rotate_cookies(force=True)
        return from_browser

    def start(self):
        """Prepare the session: fresh tokens and cookie rotation."""
        self.refresh_tokens()
        if self.auto_rotate:
            self.rotate_cookies()

    def _build_form(self, prompt: str) -> bytes:
        """Build the RPC body sent to StreamGenerate.

        The wire format is a positional JSON array; only a handful of slots
        matter and the rest must stay null.
        """
        inner = [None] * 81
        inner[0] = [prompt, 0, None, None, None, None, 0]
        inner[1] = [self.language]

        # Conversation metadata: [cid, rid, "", None x6, ""]
        metadata = ["", "", ""] + [None] * 6 + [""]
        metadata[0] = self.cid or ""
        metadata[1] = self.rid or ""
        inner[2] = metadata

        inner[6] = [1]
        inner[7] = 1            # streaming
        inner[10] = 1
        inner[11] = 0
        inner[17] = [[0]]
        inner[18] = 0
        inner[27] = 1
        inner[30] = [4]
        inner[41] = [1]
        inner[53] = 0
        inner[59] = str(uuid.uuid4()).upper()
        inner[61] = []
        inner[68] = 1
        inner[79] = 1
        inner[80] = 1

        f_req = json.dumps(
            [None, json.dumps(inner, ensure_ascii=False)], ensure_ascii=False
        )
        return urllib.parse.urlencode({"at": self.at, "f.req": f_req}).encode("utf-8")

    @staticmethod
    def _parse_frame(line: str):
        """Return (cid, rid, texts) for one stream line, or None."""
        if not line.startswith("[["):
            return None
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            return None

        cid = rid = None
        texts = []
        for part in data:
            if not (isinstance(part, list) and len(part) > 2):
                continue
            body_raw = part[2]
            if not isinstance(body_raw, str):
                continue
            try:
                body = json.loads(body_raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(body, list):
                continue

            if len(body) > 1 and isinstance(body[1], list) and len(body[1]) >= 2:
                if isinstance(body[1][0], str) and body[1][0].startswith("c_"):
                    cid = body[1][0]
                if isinstance(body[1][1], str) and body[1][1].startswith("r_"):
                    rid = body[1][1]

            candidates = body[4] if len(body) > 4 and isinstance(body[4], list) else []
            for candidate in candidates:
                if not (isinstance(candidate, list) and len(candidate) > 1):
                    continue
                content = candidate[1]
                if isinstance(content, list):
                    text = "".join(x for x in content if isinstance(x, str))
                    if text:
                        texts.append(text)

            # Errors occasionally reported by the server.
            error = None
            try:
                error = part[5][2][0][1][0]
            except (IndexError, TypeError, KeyError):
                error = None
            if error:
                raise GeminiError(f"Gemini returned an error (code {error}).")

        return cid, rid, texts

    def send(self, prompt: str, on_delta=None) -> str:
        """Send one message.

        On an expired session, recover and retry once. On a transient network
        or server failure, retry up to three times with backoff, but only if
        nothing has been streamed to the caller yet.
        """
        emitted = False

        def track(delta: str):
            nonlocal emitted
            if delta:
                emitted = True
            if on_delta:
                on_delta(delta)

        callback = track if on_delta else None
        retries_left = 3
        recovered = False
        while True:
            try:
                return self._send_once(prompt, callback)
            except AuthError:
                if recovered:
                    raise
                recovered = True
                # Second chance: re-import the cookies from the browser.
                try:
                    self.recover()
                except Exception as exc:
                    raise GeminiError(
                        f"Session expired and automatic recovery failed: {exc}"
                    ) from exc
            except TransientError:
                retries_left -= 1
                if emitted or retries_left <= 0:
                    raise
                time.sleep(1.5 * (3 - retries_left))

    def _send_once(self, prompt: str, on_delta=None) -> str:
        if self.at is None:
            self.refresh_tokens()

        params = {
            "hl": self.language,
            "_reqid": str(self.reqid),
            "rt": "c",
        }
        if self.build_label:
            params["bl"] = self.build_label
        if self.session_id:
            params["f.sid"] = self.session_id
        url = STREAM_URL + "?" + urllib.parse.urlencode(params)

        headers = self._headers(
            {
                "Content-Type": "application/x-www-form-urlencoded;charset=utf-8",
                "X-Same-Domain": "1",
                "x-goog-ext-73010989-jspb": "[0]",
                "x-goog-ext-73010990-jspb": "[0,0,0]",
                "x-goog-ext-525005358-jspb": '["%s",1]'
                % str(uuid.uuid4()).upper(),
            }
        )
        request = urllib.request.Request(
            url, data=self._build_form(prompt), headers=headers, method="POST"
        )

        last_text = ""
        seen_any = False
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                for raw_line in response:
                    line = raw_line.decode("utf-8", "replace").strip()
                    parsed = self._parse_frame(line)
                    if not parsed:
                        continue
                    cid, rid, texts = parsed
                    if cid:
                        self.cid = cid
                    if rid:
                        self.rid = rid
                    if not texts:
                        continue
                    full = max(texts, key=len)
                    if full != last_text:
                        if on_delta:
                            if full.startswith(last_text):
                                on_delta(full[len(last_text):])
                            else:
                                on_delta(full)
                        last_text = full
                        seen_any = True
        except urllib.error.HTTPError as exc:
            if exc.code in (400, 401, 403):
                raise AuthError(
                    f"Request refused (HTTP {exc.code}): cookies or token expired."
                ) from exc
            if exc.code == 429 or exc.code >= 500:
                raise TransientError(
                    f"Gemini temporarily unavailable (HTTP {exc.code})."
                ) from exc
            raise GeminiError(f"Request refused (HTTP {exc.code}).") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise TransientError(f"Network error: {reason}") from exc
        finally:
            self.reqid += 100000

        if not seen_any or not last_text:
            raise GeminiError("Empty response received from Gemini.")
        return last_text

    def new_conversation(self):
        """Forget the conversation ids so the next message starts a new chat."""
        self.cid = ""
        self.rid = ""


# ---------------------------------------------------------------------- CLI


def print_delta(chunk: str):
    sys.stdout.write(chunk)
    sys.stdout.flush()


def run_interactive(chat: GeminiChat):
    print("Gemini chat — /new, /id, /help, /quit (Ctrl+D to quit)")
    print("-" * 60)

    while True:
        try:
            prompt = input("\nYou > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye!")
            return

        if not prompt:
            continue
        lowered = prompt.lower()
        if lowered in ("/quit", "/exit", "/q"):
            print("Bye!")
            return
        if lowered == "/new":
            chat.new_conversation()
            print("(new conversation)")
            continue
        if lowered == "/id":
            print(f"cid = {chat.cid or '(none)'}")
            print(f"rid = {chat.rid or '(none)'}")
            continue
        if lowered == "/help":
            print("/new  new conversation\n/id   identifiers\n/quit quit")
            continue

        print("\nGemini > ", end="", flush=True)
        try:
            chat.send(prompt, on_delta=print_delta)
        except GeminiError as exc:
            print(f"\n[error] {exc}")
            continue
        print()


def prepare_chat(args) -> GeminiChat | None:
    """Get cookies (browser first, then file) and prepare the session."""
    cookie_path = args.cookies or DEFAULT_COOKIES
    cookie_header = None

    if not args.no_browser:
        try:
            cookie_header, count, db_path = cookie_import.fetch_and_save(
                cookie_path, quiet=True
            )
            print(
                f"[cookies] {count} cookies imported from {db_path.parent.name}",
                file=sys.stderr,
            )
        except cookie_import.CookieError as exc:
            print(f"[cookies] browser import failed: {exc}", file=sys.stderr)

    if cookie_header is None:
        try:
            cookie_header = load_cookie_header(cookie_path)
        except GeminiError as exc:
            print(f"[error] {exc}", file=sys.stderr)
            return None

    chat = GeminiChat(
        cookie_header,
        language=args.lang,
        timeout=args.timeout,
        cookie_path=cookie_path,
    )
    chat.auto_rotate = not args.no_rotate

    try:
        chat.start()
    except AuthError as exc:
        # Last chance: re-import from the browser and try once more.
        if not args.no_browser and chat.reload_cookies_from_browser():
            try:
                chat.start()
                return chat
            except GeminiError as retry_exc:
                print(f"[error] {retry_exc}", file=sys.stderr)
                return None
        print(f"[error] {exc}", file=sys.stderr)
        return None
    except GeminiError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return None

    return chat


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="gemini-web chat",
        description="Command-line chat with gemini.google.com.",
    )
    parser.add_argument("prompt", nargs="*", help="message to send (one-shot mode)")
    parser.add_argument(
        "--cookies",
        type=Path,
        default=None,
        help="file containing the Cookie header (default: cookies.txt)",
    )
    parser.add_argument("--lang", default="en", help="answer language (default: en)")
    parser.add_argument(
        "--new", action="store_true", help="start a new conversation"
    )
    parser.add_argument(
        "--import-har",
        type=Path,
        metavar="HAR",
        help="extract the cookies from a HAR file and exit",
    )
    parser.add_argument(
        "--timeout", type=float, default=180, help="network timeout in seconds"
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="do not read the cookies from the browser",
    )
    parser.add_argument(
        "--no-rotate",
        action="store_true",
        help="do not refresh the session through RotateCookies",
    )
    args = parser.parse_args(argv)

    if args.import_har:
        target = args.cookies or DEFAULT_COOKIES
        try:
            cookie_header = import_cookies_from_har(args.import_har)
        except GeminiError as exc:
            print(f"[error] {exc}", file=sys.stderr)
            return 1
        try:
            cookie_import.write_private_file(target, cookie_header + "\n")
        except OSError as exc:
            print(f"[error] could not write {target}: {exc}", file=sys.stderr)
            return 1
        print(f"Cookies imported into {target} (mode 600).")
        return 0

    chat = prepare_chat(args)
    if chat is None:
        return 1

    if args.prompt:
        if args.new:
            chat.new_conversation()
        try:
            chat.send(" ".join(args.prompt), on_delta=print_delta)
        except GeminiError as exc:
            print(f"\n[error] {exc}", file=sys.stderr)
            return 1
        print()
        return 0

    if args.new:
        chat.new_conversation()
    run_interactive(chat)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
