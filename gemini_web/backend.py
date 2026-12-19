"""One shared Gemini session, handling one turn at a time.

The backend keeps a single Gemini conversation alive across requests so that
following up in the same client thread does not create a new chat in the Gemini
web interface. A re-entrant lock serializes every turn: `plan_turn()` and
`ask()` must always see the same conversation state.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from . import cookies as cookie_import
from .client import GeminiChat, GeminiError
from .config import DEFAULT_COOKIES
from .log import log
from .prompts import TRANSIENT_ERROR_RE, message_key, new_messages


class GeminiBackend:
    """A single Gemini session shared by every request, behind a lock."""

    def __init__(
        self,
        cookie_path=None,
        language="en",
        use_browser=True,
        use_rotate=True,
        timeout=300,
        reuse_conversation=True,
    ):
        self.cookie_path = Path(cookie_path) if cookie_path else DEFAULT_COOKIES
        self.language = language
        self.use_browser = use_browser
        self.use_rotate = use_rotate
        self.timeout = timeout
        # One Gemini conversation for the whole client conversation: otherwise
        # every message creates a new chat in the Gemini web interface.
        self.reuse_conversation = reuse_conversation
        self.last_keys = []
        # Re-entrant: the whole turn is held by `server.do_POST`, and
        # `plan_turn()` / `ask()` take it again to stay safe when called alone.
        self.lock = threading.RLock()
        self.chat = None
        self.error = None

    def _load_cookies(self):
        header = None
        if self.use_browser:
            try:
                header, count, db = cookie_import.fetch_and_save(
                    self.cookie_path, quiet=True
                )
                log(f"{count} cookies imported from {db.parent.name}")
            except cookie_import.CookieError as exc:
                log(f"browser import failed: {exc}")
        if header is None:
            from .client import load_cookie_header

            header = load_cookie_header(self.cookie_path)
        return header

    def health(self) -> dict:
        """Non-secret status of the shared session (for /health)."""
        with self.lock:
            return {
                "ready": self.chat is not None and self.error is None,
                "conversation_reused": self.reuse_conversation,
                "error": self.error,
            }

    def ensure(self):
        """Prepare the session if needed (idempotent)."""
        if self.chat is not None and self.error is None:
            return
        header = self._load_cookies()
        chat = GeminiChat(
            header,
            language=self.language,
            timeout=self.timeout,
            cookie_path=self.cookie_path,
        )
        chat.auto_rotate = self.use_rotate
        chat.start()
        self.chat = chat
        self.error = None

    def plan_turn(self, messages):
        """Decide whether this request continues the current Gemini chat.

        Returns `(continuing, delta)` where `delta` only holds the messages that
        arrived since the previous request. When the client follows the same
        thread, Gemini already has the context and only the tail is sent; as
        soon as the history diverges (new conversation, edited message,
        regeneration) a clean conversation is started.
        """
        with self.lock:
            if not self.reuse_conversation:
                return False, messages

            keys = [message_key(m) for m in messages if m.get("role") != "system"]
            previous = self.last_keys
            self.last_keys = keys

            if (
                not previous
                or len(keys) <= len(previous)
                or keys[: len(previous)] != previous
            ):
                return False, messages

            # Answers already produced come back in the client history: there is
            # no need to send them to Gemini again, it already knows them.
            delta = [
                m
                for m in new_messages(messages, len(previous))
                if m.get("role") != "assistant" or m.get("tool_calls")
            ]
            return (True, delta) if delta else (False, messages)

    def ask(self, prompt: str, on_delta=None, new_conversation=False) -> str:
        """Send one prompt, retrying when Gemini returns a transient error."""
        with self.lock:
            try:
                self.ensure()
            except (GeminiError, cookie_import.CookieError) as exc:
                self.error = str(exc)
                raise

            emitted = False

            def forward(delta):
                nonlocal emitted
                emitted = True
                if on_delta:
                    on_delta(delta)

            answer = ""
            # Gemini sometimes returns a generic error message after a large
            # generation: that is not an answer, so retry inside the same
            # conversation (no new chat for a simple replay).
            if new_conversation:
                self.chat.new_conversation()
            for attempt in range(3):
                try:
                    answer = self.chat.send(
                        prompt, on_delta=forward if on_delta else None
                    )
                    self.error = None
                except GeminiError as exc:
                    self.error = str(exc)
                    raise

                if answer.strip() and not TRANSIENT_ERROR_RE.search(answer):
                    return answer

                log(f"unusable answer from Gemini (attempt {attempt + 1}/3)")
                if emitted:
                    # Content already reached the client: do not replay.
                    return answer
                time.sleep(1.5 * (attempt + 1))
            return answer
