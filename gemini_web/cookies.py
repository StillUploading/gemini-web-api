"""Import Google cookies from a Firefox-family browser profile.

The script reads the ``cookies.sqlite`` database of the browser, keeps only the
cookies that would actually be sent to ``gemini.google.com``, and writes them as
a single ``Cookie:`` header line. The database is copied (together with its WAL
journal) before being read, so this works while the browser is running.

Supported browsers: Zen (native and Flatpak), Firefox (native, Flatpak, snap),
LibreWolf, Waterfox and Floorp. Supported platforms: Linux, macOS and Windows.

No cookie value is ever printed: only counts and paths are shown.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

from .config import DEFAULT_COOKIES


class CookieError(Exception):
    """No usable Google cookie was found."""


def _profile_globs() -> list[Path]:
    """Return every known cookie database location for this machine."""
    home = Path.home()
    globs: list[Path] = []

    # Linux: native installations.
    globs += [
        home / ".zen" / "*" / "cookies.sqlite",
        home / ".mozilla" / "firefox" / "*" / "cookies.sqlite",
        home / ".librewolf" / "*" / "cookies.sqlite",
        home / ".waterfox" / "*" / "cookies.sqlite",
        home / ".floorp" / "*" / "cookies.sqlite",
    ]
    # Linux: Flatpak and snap packages.
    globs += [
        home / ".var" / "app" / "app.zen_browser.zen" / ".zen" / "*" / "cookies.sqlite",
        home
        / ".var"
        / "app"
        / "org.mozilla.firefox"
        / ".mozilla"
        / "firefox"
        / "*"
        / "cookies.sqlite",
        home / "snap" / "firefox" / "common" / ".mozilla" / "firefox" / "*" / "cookies.sqlite",
        home
        / ".var"
        / "app"
        / "one.ablaze.floorp"
        / ".floorp"
        / "*"
        / "cookies.sqlite",
    ]

    # macOS.
    support = home / "Library" / "Application Support"
    globs += [
        support / "Firefox" / "Profiles" / "*" / "cookies.sqlite",
        support / "zen" / "Profiles" / "*" / "cookies.sqlite",
        support / "LibreWolf" / "Profiles" / "*" / "cookies.sqlite",
    ]

    # Windows.
    appdata = os.environ.get("APPDATA")
    if appdata:
        roaming = Path(appdata)
        globs += [
            roaming / "Mozilla" / "Firefox" / "Profiles" / "*" / "cookies.sqlite",
            roaming / "zen" / "Profiles" / "*" / "cookies.sqlite",
            roaming / "LibreWolf" / "Profiles" / "*" / "cookies.sqlite",
            roaming / "Waterfox" / "Profiles" / "*" / "cookies.sqlite",
            roaming / "Floorp" / "Profiles" / "*" / "cookies.sqlite",
        ]

    return globs


PROFILE_GLOBS = _profile_globs()


def _glob(pattern: Path) -> list[Path]:
    """Expand a pattern that may contain wildcards, absolute path included.

    ``Path.glob`` refuses absolute patterns, so the longest wildcard-free
    prefix is split off and used as the base directory.
    """
    text = str(pattern)
    if "*" not in text:
        return [pattern] if pattern.is_file() else []

    prefix = text.split("*", 1)[0]
    base = Path(prefix).parent
    rest = text[len(str(base)) + 1 :]
    try:
        return list(base.glob(rest))
    except (OSError, ValueError):
        return []


def find_profiles() -> list[Path]:
    """Return the cookie databases found, most recently modified first."""
    found: list[tuple[float, Path]] = []
    seen: set[Path] = set()

    for pattern in PROFILE_GLOBS:
        for path in _glob(pattern):
            resolved = path.resolve()
            if resolved in seen or not path.is_file():
                continue
            seen.add(resolved)
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            found.append((mtime, path))

    found.sort(key=lambda item: item[0], reverse=True)
    return [path for _, path in found]


def _copy_database(db_path: Path, workdir: Path) -> Path:
    """Copy db + -wal + -shm so the read stays consistent while it is in use."""
    dest = workdir / "cookies.sqlite"
    shutil.copy2(db_path, dest)
    for suffix in ("-wal", "-shm"):
        side = Path(str(db_path) + suffix)
        if side.exists():
            try:
                shutil.copy2(side, Path(str(dest) + suffix))
            except OSError:
                pass
    return dest


def read_google_cookies(db_path: Path) -> list[dict]:
    """Read the google.com cookies of one Firefox database."""
    with tempfile.TemporaryDirectory(prefix="gemini-cookies-") as tmp:
        copy = _copy_database(db_path, Path(tmp))
        connection = sqlite3.connect(str(copy))
        try:
            rows = connection.execute(
                "SELECT host, name, value, path, expiry, creationTime, originAttributes "
                "FROM moz_cookies "
                "WHERE host = 'google.com' OR host = '.google.com' "
                "OR host LIKE '%.google.com'"
            ).fetchall()
        except sqlite3.DatabaseError as exc:
            raise CookieError(f"Unreadable cookie database ({db_path}): {exc}")
        finally:
            connection.close()

    now = time.time()
    cookies = []
    for host, name, value, path, expiry, creation, origin_attrs in rows:
        if not name or value is None:
            continue
        # Container tabs and partitioned cookies are not sent by a regular tab.
        if origin_attrs:
            continue
        # Firefox may store the expiry in seconds or in milliseconds.
        expires_at = expiry or 0
        if expires_at > 10**12:
            expires_at = expires_at / 1000
        if expires_at and expires_at < now:
            continue
        cookies.append(
            {
                "host": host or "",
                "name": name,
                "value": value,
                "path": path or "/",
                "expiry": expires_at,
                "creation": creation or 0,
            }
        )
    return cookies


def _host_matches(host: str, request_host: str) -> bool:
    """True if a cookie stored for `host` is sent to `request_host`."""
    host = host.lower()
    if host.startswith("."):
        domain = host[1:]
        return request_host == domain or request_host.endswith("." + domain)
    return host == request_host


def build_cookie_header(cookies, request_host: str = "gemini.google.com") -> str:
    """Build the Cookie header exactly as the browser would send it to Gemini."""
    candidates = [c for c in cookies if _host_matches(c["host"], request_host)]

    # Priority: exact-host cookie over domain cookie; then the most recent one.
    def priority(cookie):
        exact = cookie["host"].lstrip(".") == request_host
        return (not exact, -cookie["creation"])

    best: dict[str, str] = {}
    for cookie in sorted(candidates, key=priority):
        best.setdefault(cookie["name"], cookie["value"])

    if "__Secure-1PSID" not in best:
        raise CookieError(
            "No Google session cookie (__Secure-1PSID) found. "
            "Sign in to gemini.google.com in the browser first."
        )
    return "; ".join(f"{name}={best[name]}" for name in sorted(best))


def fetch_cookie_header():
    """Return (Cookie header, cookie count, database path)."""
    profiles = find_profiles()
    if not profiles:
        raise CookieError(
            "No compatible browser profile found "
            "(Zen, Firefox, LibreWolf, Waterfox, Floorp)."
        )

    errors = []
    for db_path in profiles:
        try:
            cookies = read_google_cookies(db_path)
        except CookieError as exc:
            errors.append(str(exc))
            continue
        if not cookies:
            continue
        try:
            header = build_cookie_header(cookies)
        except CookieError as exc:
            errors.append(f"{db_path}: {exc}")
            continue
        return header, len(cookies), db_path

    detail = ("\n  - " + "\n  - ".join(errors)) if errors else ""
    raise CookieError("No profile contains a signed-in Google session." + detail)


def write_private_file(path: Path, text: str) -> None:
    """Atomically write `text` to `path`, owner-only when supported.

    Writing to a temporary file in the same directory and replacing the target
    avoids truncating an existing cookie file if the process stops midway.
    ``chmod`` is best-effort: on Windows file permissions are inherited from
    the user profile. Newlines are always ``\\n``.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        try:
            os.chmod(tmp_name, 0o600)
        except OSError:
            pass
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def fetch_and_save(out_path: Path = DEFAULT_COOKIES, quiet: bool = False):
    """Extract the cookies, write them to `out_path`, return (header, count, db)."""
    header, count, db_path = fetch_cookie_header()
    out_path = Path(out_path)
    write_private_file(out_path, header + "\n")
    if not quiet:
        print(f"{count} Google cookies imported from {db_path}")
        print(f"Written to {out_path} (mode 600)")
    return header, count, db_path


def main(argv=None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="Import Google cookies from the browser into cookies.txt."
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_COOKIES,
        help="output file (default: cookies.txt)",
    )
    parser.add_argument(
        "--list-profiles",
        action="store_true",
        help="list the detected browser profiles and exit",
    )
    parser.add_argument("--quiet", action="store_true", help="print nothing")
    args = parser.parse_args(argv)

    if args.list_profiles:
        profiles = find_profiles()
        if not profiles:
            print("No profile detected.")
            return 1
        for path in profiles:
            print(path)
        return 0

    try:
        fetch_and_save(args.out, quiet=args.quiet)
    except CookieError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
