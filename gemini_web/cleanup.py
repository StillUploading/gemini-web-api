"""Remove local cookies and every trace left by gemini-web.

Deletes the imported Google cookies, the HAR captures, the logs, the Python
caches, the temporary database copies and — with ``--history`` — the shell
history lines that contain a session value.

No cookie value is ever printed: only paths and counts are shown.

This script removes the cookies *on this machine*. It does not revoke the
session on Google's side (see the reminder printed at the end).
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import socket
import sys
import tempfile
import time
from pathlib import Path

from .config import CACHE_DIR, PROJECT_ROOT

# Markers of a Google session in a text file. Kept as a regex fragment so the
# scanner matches real values, never this file itself (see SOURCE_SUFFIXES).
SECRET_RE = re.compile(r"__Secure-(?:1|3)PSID|1PSIDTS|SIDCC|RotateCookies|Cookie: ")

# Files that legitimately mention the cookie *names* (this project's own code).
SOURCE_SUFFIXES = {".py", ".pyc", ".md", ".sh", ".bat", ".ps1", ".txt.example"}

TMP_COOKIE_PREFIX = "gemini-cookies-"


def human(size: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f}{unit}" if unit == "B" else f"{size:.1f}{unit}"
        size /= 1024
    return f"{size:.1f}GB"


def path_size(path: Path) -> str:
    try:
        if path.is_file():
            return human(path.stat().st_size)
        total = 0
        for child in path.rglob("*"):
            if child.is_file():
                total += child.stat().st_size
        return human(total)
    except OSError:
        return "?"


def server_likely_running() -> bool:
    """Soft check: is something listening on the default API port?"""
    for port in (8765,):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return True
        except OSError:
            continue
    return False


class Cleaner:
    def __init__(self, dry_run: bool, assume_yes: bool, history: bool):
        self.dry_run = dry_run
        self.assume_yes = assume_yes
        self.history = history

    # ------------------------------------------------------------- reporting

    def _report(self, path: Path, label: str, size: str):
        if self.dry_run:
            print(f"  [would remove] {label:<30} {size:>7}  {path}")
        else:
            print(f"  [removed]      {label:<30} {size:>7}  {path}")

    # -------------------------------------------------------------- deleting

    def delete(self, path: Path, label: str):
        if not path.exists() and not path.is_symlink():
            return
        resolved = path.resolve()
        if resolved in (Path("/"), Path.home(), PROJECT_ROOT):
            raise SystemExit(f"refusing to remove a protected path: {path}")

        size = path_size(path)
        if not self.dry_run:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                try:
                    path.unlink()
                except OSError:
                    return
        self._report(path, label, size)

    # ----------------------------------------------------------------- steps

    def cookies(self):
        print("Cookies:")
        found = False
        patterns = [PROJECT_ROOT.glob("cookies*"), PROJECT_ROOT.glob("*.har")]
        for matches in patterns:
            for path in sorted(matches):
                if path.is_file():
                    found = True
                    label = "HAR capture" if path.suffix == ".har" else "Google cookies"
                    self.delete(path, label)
        if not found:
            print("  no cookie file found.")

    def session(self):
        print("\nSession:")
        # Current marker plus the legacy location from older versions.
        for marker in (CACHE_DIR, PROJECT_ROOT / ".last_rotate"):
            self.delete(marker, "rotation marker")

    def logs(self):
        print("\nLogs:")
        found = False
        for path in sorted(PROJECT_ROOT.glob("*.log")):
            found = True
            self.delete(path, "server log")
        nohup = PROJECT_ROOT / "nohup.out"
        if nohup.exists():
            found = True
            self.delete(nohup, "server log")
        if not found:
            print("  no log found.")

    def caches(self):
        print("\nCaches:")
        found = False
        for path in sorted(PROJECT_ROOT.rglob("__pycache__")):
            found = True
            self.delete(path, "Python cache")
        # Bytecode left outside a __pycache__ directory (rare, but possible).
        for path in sorted(PROJECT_ROOT.rglob("*.pyc")):
            if "__pycache__" in path.parts:
                continue
            found = True
            self.delete(path, "Python bytecode")
        if not found:
            print("  no cache found.")

    def temporary(self):
        print("\nTemporary copies:")
        found = False
        tmp = Path(tempfile.gettempdir())
        for path in sorted(tmp.glob(TMP_COOKIE_PREFIX + "*")):
            found = True
            self.delete(path, "temporary cookie copy")
        dump_dir = os.environ.get("GEMINI_DUMP_DIR")
        if dump_dir and Path(dump_dir).is_dir():
            found = True
            self.delete(Path(dump_dir), "request dumps")
        if not found:
            print("  no temporary copy found.")

    # --------------------------------------------------------------- history

    def _history_files(self) -> list[Path]:
        home = Path.home()
        files = [
            home / ".bash_history",
            home / ".zsh_history",
            home / ".local" / "share" / "fish" / "fish_history",
            home / ".histfile",
        ]
        appdata = os.environ.get("APPDATA")
        if appdata:
            # PowerShell console history on Windows.
            files.append(
                Path(appdata)
                / "Microsoft"
                / "Windows"
                / "PowerShell"
                / "PSReadLine"
                / "ConsoleHost_history.txt"
            )
        return [f for f in files if f.is_file()]

    def scrub_history(self):
        print("\nShell history:")
        cleaned = False
        for path in self._history_files():
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines(True)
            except OSError:
                continue
            hits = [line for line in lines if SECRET_RE.search(line)]
            if not hits:
                continue
            cleaned = True
            if self.dry_run:
                print(f"  [would clean] {len(hits)} line(s) in {path}")
                continue
            backup = path.with_name(f"{path.name}.cleanup-backup-{time.strftime('%Y%m%d-%H%M%S')}")
            try:
                shutil.copy2(path, backup)
                backup.chmod(0o600)
                keep = [line for line in lines if not SECRET_RE.search(line)]
                path.write_text("".join(keep), encoding="utf-8")
                path.chmod(0o600)
            except OSError as exc:
                print(f"  could not rewrite {path}: {exc}")
                continue
            print(f"  [cleaned]     {len(hits)} line(s) in {path}")
            print(f"                backup: {backup} (delete it once checked)")
        if not cleaned:
            print("  no trace in the shell history.")

    # ---------------------------------------------------------------- verify

    def verify(self) -> int:
        print("== Verification: looking for leftover session values ==")
        found = False

        def scan(path: Path, label: str):
            nonlocal found
            if path.is_dir():
                candidates = path.rglob("*")
            else:
                candidates = [path]
            for item in candidates:
                if not item.is_file():
                    continue
                if item.suffix.lower() in SOURCE_SUFFIXES:
                    continue
                try:
                    data = item.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                if SECRET_RE.search(data):
                    found = True
                    print(f"  {label}: {item}")

        scan(PROJECT_ROOT, "contains a session")

        # Temporary directories: regular files only, so a FIFO is never opened.
        tmp = Path(tempfile.gettempdir())
        for item in tmp.glob("*"):
            if item.is_dir() and TMP_COOKIE_PREFIX in item.name:
                scan(item, "temporary copy")
            elif item.is_file() and item.suffix in (".log", ".har", ".sqlite"):
                scan(item, "contains a session")

        for path in self._history_files():
            try:
                count = sum(
                    1
                    for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
                    if SECRET_RE.search(line)
                )
            except OSError:
                continue
            if count:
                found = True
                print(f"  shell history: {count} line(s) in {path}")

        for backup in sorted(Path.home().glob("*/.cleanup-backup-*")):
            found = True
            print(f"  history backup to delete: {backup}")

        if not found:
            print("  no session trace found.")
            return 0
        print("\n  Some traces remain (see above).")
        return 1


def print_reminder() -> None:
    """Print the reminder shown after a real cleanup."""
    print("Cleanup done.")
    print()
    print("Good to know:")
    print("  - These cookies are NOT revoked at Google: the session stays valid")
    print("    until it is closed on the account side. To really cut it, sign out")
    print("    of gemini.google.com in the browser, or revoke the device at")
    print("    myaccount.google.com > Security > Your devices.")
    print("  - On the next run, cookies are imported again from the browser by")
    print("    design. To avoid that, use --no-browser, or sign out in the browser.")
    print("  - If --history was used, the history backup still holds the old")
    print("    values: delete it once checked.")
    print("  - Confirm that nothing is left: python -m gemini_web.cleanup --verify")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="gemini-web cleanup",
        description="Remove cookies and local traces left by gemini-web.",
    )
    parser.add_argument(
        "-n", "--dry-run", action="store_true", help="show what would be removed"
    )
    parser.add_argument("-y", "--yes", action="store_true", help="do not ask")
    parser.add_argument(
        "--history", action="store_true", help="also clean the shell history"
    )
    parser.add_argument(
        "--verify", action="store_true", help="check that nothing is left, then exit"
    )
    args = parser.parse_args(argv)

    cleaner = Cleaner(args.dry_run, args.yes, args.history)

    if args.verify:
        return cleaner.verify()

    if server_likely_running():
        print(
            "warning: something is listening on 127.0.0.1:8765 (the API?). "
            "Stop the server for a complete cleanup.",
            file=sys.stderr,
        )

    print(f"== Cleaning {PROJECT_ROOT} ==")
    if args.dry_run:
        print("   (dry run: nothing will be deleted)")
    print()

    if not args.dry_run and not args.yes:
        if not sys.stdin.isatty():
            print(
                "error: no terminal to confirm. Re-run with --yes.",
                file=sys.stderr,
            )
            return 2
        answer = input("Delete the cookies and local traces? [y/N] ").strip().lower()
        if answer not in ("y", "yes", "o", "oui"):
            print("Aborted.")
            return 1

    cleaner.cookies()
    cleaner.session()
    cleaner.logs()
    cleaner.caches()
    cleaner.temporary()

    if args.history:
        cleaner.scrub_history()
    else:
        print("\n  shell history not scanned (re-run with --history to clean it).")

    print()
    if args.dry_run:
        print("Dry run finished. Run again without --dry-run to delete.")
        return 0

    print_reminder()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
