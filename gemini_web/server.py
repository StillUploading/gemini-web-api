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
import json
import os
import re
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .backend import GeminiBackend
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

BACKEND: GeminiBackend | None = None

# CORS origins: local machine only. The server exposes an authenticated Google
# session with no password, so a `*` would let any visited website drive the
# account.
LOCAL_ORIGIN_RE = re.compile(
    r"^https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?$"
)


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

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Invalid JSON: {exc}")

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
        self.send_response(204)
        origin = self._cors_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "*")
            self.send_header("Vary", "Origin")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path == "/health":
            self._send_json(200, {"status": "ok"})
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
        path = self.path.split("?", 1)[0].rstrip("/")
        if path != "/v1/chat/completions":
            self._send_error_json(404, f"Unknown route: {path}", "not_found")
            return

        try:
            payload = self._read_json()
        except ValueError as exc:
            self._send_error_json(400, str(exc))
            return

        dump_dir = os.environ.get("GEMINI_DUMP_DIR")
        if dump_dir:
            try:
                os.makedirs(dump_dir, exist_ok=True)
                name = f"{time.strftime('%H%M%S')}-{uuid.uuid4().hex[:6]}.json"
                with open(os.path.join(dump_dir, name), "w", encoding="utf-8") as fh:
                    json.dump(payload, fh, ensure_ascii=False, indent=1)
            except OSError:
                pass

        messages = payload.get("messages") or []
        tools = [
            tool
            for tool in (payload.get("tools") or [])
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
                except Exception as exc:  # noqa: BLE001 - forwarded to the client
                    log(f"stream error: {exc}")
                    err = {"error": {"message": str(exc), "type": "api_error"}}
                    try:
                        self._chunk(
                            b"data: "
                            + json.dumps(err, ensure_ascii=False).encode("utf-8")
                            + b"\n\n"
                        )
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
    args = parser.parse_args(argv)

    global BACKEND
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
        log(f"session not ready at startup: {exc}")

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.daemon_threads = True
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
