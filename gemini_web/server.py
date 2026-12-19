"""HTTP API compatible with OpenAI, backed by Gemini Web.

It reuses `client.py` (so the automatic browser cookies and the session
rotation) and exposes:

    GET  /health
    GET  /v1/models
    POST /v1/chat/completions   (JSON or SSE streaming)

This lets OpenCode — or any OpenAI client — use Gemini without an API key.

    python -m gemini_web.server                 # http://127.0.0.1:8765/v1
    python -m gemini_web.server --port 9000
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import signal
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .backend import GeminiBackend
from .client import AuthError, GeminiError
from .cookies import CookieError
from .log import log
from .prompts import (
    build_continuation_prompt,
    build_router_prompt,
    final_content,
    last_user_text,
    messages_to_prompt,
    should_retry,
)
from .tools import parse_tool_calls

DEFAULT_MODEL = "gemini-web"
MAX_BODY_BYTES = 10 * 1024 * 1024

BACKEND: GeminiBackend | None = None
API_KEY: str | None = None
BIND_HOST = "127.0.0.1"

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}

CORS_ALLOW_HEADERS = "Content-Type, Authorization, X-API-Key"

# CORS origins: local machine only. The server exposes an authenticated Google
# session with no password, so a `*` would let any visited website drive the
# account.
LOCAL_ORIGIN_RE = re.compile(
    r"^https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?$"
)


class RequestError(Exception):
    """Client-side request problem that maps to an HTTP error response."""

    def __init__(self, status: int, message: str, kind="invalid_request_error"):
        super().__init__(message)
        self.status = status
        self.message = message
        self.kind = kind


def _strip_host_header(value: str) -> str:
    """Return the host part of a Host header, without the port or brackets."""
    value = value.strip().lower()
    if value.startswith("["):
        end = value.find("]")
        if end != -1:
            return value[1:end]
    if value.count(":") == 1:
        return value.split(":", 1)[0]
    return value


def _host_allowed(host_header: str | None) -> bool:
    """Reject foreign Host headers to prevent DNS-rebinding attacks.

    The check is only enforced when the server is bound to a loopback address;
    an explicit non-loopback bind is the operator's choice.
    """
    if not host_header:
        return True
    bind = (BIND_HOST or "127.0.0.1").strip().lower()
    bind_host = bind[1:-1] if bind.startswith("[") and bind.endswith("]") else bind
    if bind_host in LOOPBACK_HOSTS or bind_host.startswith("127."):
        allowed = set(LOOPBACK_HOSTS)
        allowed.add(bind_host)
        return _strip_host_header(host_header) in allowed
    return True


def _validate_payload(payload):
    """Validate the minimal OpenAI request shape; raise RequestError on bad input."""
    if not isinstance(payload, dict):
        raise RequestError(400, "Request body must be a JSON object.")
    messages = payload.get("messages") or []
    if not isinstance(messages, list):
        raise RequestError(400, "'messages' must be a list.")
    for index, message in enumerate(messages):
        if not isinstance(message, dict) or not isinstance(message.get("role"), str):
            raise RequestError(
                400,
                f"messages[{index}] must be an object with a string 'role'.",
            )
    tools = payload.get("tools") or []
    if not isinstance(tools, list):
        raise RequestError(400, "'tools' must be a list.")
    model = payload.get("model")
    if model is not None and not isinstance(model, str):
        raise RequestError(400, "'model' must be a string.")
    return messages, tools


def _tool_error_note() -> str:
    """Correction instruction sent when the previous JSON was unreadable."""
    return (
        "Your previous reply was not valid JSON: double quotes inside a string "
        'must be escaped as \\". Reply again with valid JSON only.'
    )


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "GeminiWebAPI/1.0"

    # ------------------------------------------------------------------ utils

    def _cors_origin(self):
        """Return the origin to allow, or None.

        Only a local origin is accepted: a remote page must not be able to talk
        to the API, which uses the user's Google session.
        """
        origin = self.headers.get("Origin")
        if origin and LOCAL_ORIGIN_RE.match(origin.strip()):
            return origin.strip()
        return None

    def _send_json(self, status: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if self.close_connection:
            self.send_header("Connection", "close")
        origin = self._cors_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, status: int, message: str, kind="api_error"):
        self._send_json(
            status, {"error": {"message": message, "type": kind, "code": status}}
        )

    def _supplied_key(self) -> str | None:
        header = self.headers.get("Authorization") or ""
        if header.strip():
            parts = header.strip().split(None, 1)
            if len(parts) == 2 and parts[0].lower() == "bearer":
                return parts[1].strip()
            return None
        key = self.headers.get("X-API-Key")
        return key.strip() if key else None

    def _check_access(self) -> bool:
        """Enforce Host allow-listing and optional API key authentication."""
        if not _host_allowed(self.headers.get("Host")):
            self.close_connection = True
            self._send_error_json(
                403, "Host header not allowed.", "invalid_request_error"
            )
            return False
        if API_KEY:
            supplied = self._supplied_key()
            if supplied is None or not hmac.compare_digest(
                supplied.encode("utf-8"), API_KEY.encode("utf-8")
            ):
                self.close_connection = True
                self._send_error_json(
                    401, "Invalid or missing API key.", "authentication_error"
                )
                return False
        return True

    def _read_json(self):
        raw_length = self.headers.get("Content-Length")
        if raw_length is None or not raw_length.strip():
            return {}
        try:
            length = int(raw_length)
        except (TypeError, ValueError):
            self.close_connection = True
            raise RequestError(400, "Invalid Content-Length header.")
        if length < 0:
            self.close_connection = True
            raise RequestError(400, "Invalid Content-Length header.")
        if length == 0:
            return {}
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            raise RequestError(
                413,
                f"Request body too large (limit {MAX_BODY_BYTES} bytes).",
            )
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RequestError(400, f"Invalid JSON: {exc}")

    def _chunk(self, data: bytes):
        self.wfile.write(f"{len(data):X}\r\n".encode("ascii"))
        self.wfile.write(data + b"\r\n")
        self.wfile.flush()

    def _start_sse(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("Transfer-Encoding", "chunked")
        origin = self._cors_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.close_connection = True

    # ----------------------------------------------------------------- routes

    def do_OPTIONS(self):
        if not _host_allowed(self.headers.get("Host")):
            self.close_connection = True
            self._send_error_json(
                403, "Host header not allowed.", "invalid_request_error"
            )
            return
        self.send_response(204)
        origin = self._cors_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", CORS_ALLOW_HEADERS)
            self.send_header("Vary", "Origin")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if not self._check_access():
            return
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path == "/health":
            session = (
                BACKEND.health() if BACKEND is not None else {"ready": False}
            )
            self._send_json(200, {"status": "ok", "session": session})
        elif path == "/v1/models":
            self._send_json(
                200,
                {
                    "object": "list",
                    "data": [
                        {
                            "id": DEFAULT_MODEL,
                            "object": "model",
                            "created": 0,
                            "owned_by": "gemini-web",
                        }
                    ],
                },
            )
        else:
            self._send_error_json(404, f"Unknown route: {path}", "not_found")

    def do_POST(self):
        if not self._check_access():
            return
        path = self.path.split("?", 1)[0].rstrip("/")
        if path != "/v1/chat/completions":
            self.close_connection = True
            self._send_error_json(404, f"Unknown route: {path}", "not_found")
            return

        try:
            payload = self._read_json()
            messages, tools = _validate_payload(payload)
        except RequestError as exc:
            self._send_error_json(exc.status, exc.message, exc.kind)
            return

        dump_dir = os.environ.get("GEMINI_DUMP_DIR")
        if dump_dir:
            try:
                os.makedirs(dump_dir, exist_ok=True)
                try:
                    os.chmod(dump_dir, 0o700)
                except OSError:
                    pass
                name = f"{time.strftime('%H%M%S')}-{uuid.uuid4().hex[:6]}.json"
                dump_path = os.path.join(dump_dir, name)
                with open(dump_path, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh, ensure_ascii=False, indent=1)
                try:
                    os.chmod(dump_path, 0o600)
                except OSError:
                    pass
            except OSError:
                pass

        tools = [
            tool
            for tool in tools
            if isinstance(tool, dict) and tool.get("function")
        ]
        allowed_names = {
            tool.get("function", {}).get("name") for tool in tools
        } - {None}
        tool_choice = payload.get("tool_choice")
        use_tools = bool(allowed_names) and (
            tool_choice is None or str(tool_choice).lower() != "none"
        )
        log(
            f"request: {len(messages)} messages, tools={len(allowed_names)}, "
            f"active={use_tools}"
        )

        if BACKEND is None:
            self._send_error_json(503, "Server not initialized.")
            return

        # One Gemini turn at a time: plan_turn() and ask() must see the same
        # conversation state, otherwise two concurrent requests can interleave
        # and one of them continues the other's thread.
        with BACKEND.lock:
            # While the client follows the same thread, keep the current Gemini
            # conversation and only send the new messages (Gemini already has
            # the rest). A new chat is created only when the history diverges.
            continuing, delta_messages = BACKEND.plan_turn(messages)
            base_messages = delta_messages if continuing else messages
            user_text = last_user_text(messages)
            log(
                "conversation reused ({} new message(s))".format(len(delta_messages))
                if continuing
                else "new conversation"
            )

            if use_tools and any(m.get("role") == "tool" for m in base_messages):
                # The agent already acted: the huge system prompt drives it into
                # a refusal, so restart from a compact continuation prompt.
                prompt = build_continuation_prompt(
                    tools, tool_choice, base_messages, user_text
                ).strip()
                mode = "continuation"
            else:
                prompt = messages_to_prompt(
                    base_messages,
                    tools if use_tools else None,
                    tool_choice,
                ).strip()
                mode = "full"
            if not prompt:
                self._send_error_json(400, "No message to send.")
                return

            router_prompt = (
                build_router_prompt(tools, tool_choice, messages) if use_tools else None
            )
            log(f"{mode} prompt: {len(prompt)} characters")

            stream = bool(payload.get("stream"))
            completion_id = f"chatcmpl-{uuid.uuid4().hex}"
            created = int(time.time())
            model = payload.get("model") or DEFAULT_MODEL

            def chunk(delta, finish=None):
                frame = {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "delta": delta,
                            "finish_reason": finish,
                        }
                    ],
                }
                return ("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n").encode(
                    "utf-8"
                )

            def find_tool_calls(answer):
                if not use_tools:
                    return None
                return parse_tool_calls(answer, allowed_names)

            def ask_with_tools():
                """Ask the model; retry in router mode only on a derailment."""
                answer = BACKEND.ask(prompt, new_conversation=not continuing)
                calls = find_tool_calls(answer)
                if calls or not router_prompt:
                    return answer, calls

                if not should_retry(answer, user_text, allowed_names):
                    log("text answer: " + " ".join(answer.split())[:160])
                    return answer, calls

                log("derailment detected (refusal, pasted code or bad JSON) -> router retry")
                retry_prompt = router_prompt
                if '"tool_calls"' in answer or '"tool_call"' in answer:
                    # The model did try to call a tool but the JSON was invalid
                    # (unescaped quotes): tell it exactly what to fix.
                    retry_prompt = build_router_prompt(
                        tools, tool_choice, messages, note=_tool_error_note()
                    )
                # Same conversation: a retry must not create one more chat.
                retry_answer = BACKEND.ask(retry_prompt)
                retry_calls = find_tool_calls(retry_answer)
                if retry_calls:
                    log("router retry: tool call obtained")
                    return retry_answer, retry_calls
                if '"tool_calls"' in retry_answer or '"tool_call"' in retry_answer:
                    log("router retry: JSON still unreadable, fallback message")
                    return final_content(retry_answer), None
                log("router retry: still no call, text answer returned")
                return (retry_answer.strip() or answer), None

            def to_openai_calls(calls):
                serialized = []
                for call in calls:
                    serialized.append(
                        {
                            "id": f"call_{uuid.uuid4().hex[:12]}",
                            "type": "function",
                            "function": {
                                "name": call["name"],
                                "arguments": json.dumps(
                                    call["arguments"], ensure_ascii=False
                                ),
                            },
                        }
                    )
                return serialized

            def stream_tool_calls(calls):
                deltas = []
                for index, call in enumerate(to_openai_calls(calls)):
                    deltas.append(
                        {
                            "index": index,
                            "id": call["id"],
                            "type": "function",
                            "function": call["function"],
                        }
                    )
                self._chunk(chunk({"tool_calls": deltas}))
                self._chunk(chunk({}, "tool_calls"))

            if stream:
                self._start_sse()
                try:
                    self._chunk(chunk({}))
                    if use_tools:
                        # With tools, wait for the full answer so a tool call can
                        # be detected before anything is sent.
                        answer, calls = ask_with_tools()
                        if calls:
                            stream_tool_calls(calls)
                        else:
                            self._chunk(chunk({"content": final_content(answer)}))
                            self._chunk(chunk({}, "stop"))
                    else:
                        BACKEND.ask(
                            prompt,
                            on_delta=lambda text: self._chunk(chunk({"content": text})),
                            new_conversation=not continuing,
                        )
                        self._chunk(chunk({}, "stop"))
                    self._chunk(b"data: [DONE]\n\n")
                except (BrokenPipeError, ConnectionResetError) as exc:
                    log(f"client disconnected during stream: {exc}")
                except Exception as exc:  # noqa: BLE001 - forwarded to the client
                    log(f"stream error: {exc}")
                    err = {"error": {"message": str(exc), "type": "api_error"}}
                    try:
                        self._chunk(
                            b"data: "
                            + json.dumps(err, ensure_ascii=False).encode("utf-8")
                            + b"\n\n"
                        )
                        self._chunk(b"data: [DONE]\n\n")
                    except OSError:
                        pass
                finally:
                    try:
                        self.wfile.write(b"0\r\n\r\n")
                        self.wfile.flush()
                    except OSError:
                        pass
                return

            try:
                if use_tools:
                    answer, calls = ask_with_tools()
                else:
                    answer, calls = (
                        BACKEND.ask(prompt, new_conversation=not continuing),
                        None,
                    )
            except (AuthError, CookieError) as exc:
                self._send_error_json(401, str(exc), "authentication_error")
                return
            except GeminiError as exc:
                self._send_error_json(502, str(exc), "backend_error")
                return
            except Exception as exc:  # noqa: BLE001
                self._send_error_json(503, str(exc), "backend_error")
                return

            if calls:
                message = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": to_openai_calls(calls),
                }
                finish_reason = "tool_calls"
            else:
                message = {"role": "assistant", "content": final_content(answer)}
                finish_reason = "stop"

            usage_prompt = max(1, len(prompt) // 4)
            usage_completion = max(1, len(answer) // 4)
            self._send_json(
                200,
                {
                    "id": completion_id,
                    "object": "chat.completion",
                    "created": created,
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": message,
                            "finish_reason": finish_reason,
                        }
                    ],
                    "usage": {
                        "prompt_tokens": usage_prompt,
                        "completion_tokens": usage_completion,
                        "total_tokens": usage_prompt + usage_completion,
                    },
                },
            )

    # ------------------------------------------------------------------- logs

    def log_message(self, fmt, *args):
        log(f"{self.address_string()} - {fmt % args}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="gemini-web serve",
        description="OpenAI-compatible API for Gemini Web.",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--cookies", default=None, help="cookie file (default: cookies.txt)"
    )
    parser.add_argument("--lang", default="en")
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument(
        "--no-browser", action="store_true", help="do not read cookies from the browser"
    )
    parser.add_argument(
        "--no-rotate", action="store_true", help="do not refresh the session"
    )
    parser.add_argument(
        "--no-reuse",
        action="store_true",
        help="create a new Gemini chat for every request (legacy behaviour)",
    )
    parser.add_argument(
        "--api-key",
        default=None,
        help="require this API key (or set GEMINI_WEB_API_KEY)",
    )
    args = parser.parse_args(argv)

    global BACKEND, API_KEY, BIND_HOST
    API_KEY = args.api_key or os.environ.get("GEMINI_WEB_API_KEY") or None
    BIND_HOST = args.host
    if args.host not in ("127.0.0.1", "localhost", "::1") and not args.host.startswith(
        "127."
    ):
        log(
            "warning: binding to a non-loopback address"
            + ("" if API_KEY else " without an API key")
        )
    BACKEND = GeminiBackend(
        cookie_path=args.cookies,
        language=args.lang,
        use_browser=not args.no_browser,
        use_rotate=not args.no_rotate,
        timeout=args.timeout,
        reuse_conversation=not args.no_reuse,
    )

    # Prepare at startup: if it fails we still start, and the next request will
    # try again (useful when the browser signs in afterwards).
    try:
        BACKEND.ensure()
        log("Gemini session ready")
    except Exception as exc:  # noqa: BLE001
        BACKEND.error = str(exc)
        log(f"session not ready at startup: {exc}")

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.daemon_threads = True

    def _handle_sigterm(signum, frame):
        raise KeyboardInterrupt

    if hasattr(signal, "SIGTERM"):
        try:
            signal.signal(signal.SIGTERM, _handle_sigterm)
        except (OSError, ValueError):
            pass

    log(f"listening on http://{args.host}:{args.port}/v1 (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("stopped")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
