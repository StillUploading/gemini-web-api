"""Tolerant parsing of the tool-call JSON protocol.

Gemini Web is a chat model, not a function-calling model: tool calls are
requested as a plain JSON object inside the answer text. That JSON is often
slightly broken, so everything here is written to recover from the usual
mistakes (Markdown fences, unescaped double quotes, raw newlines, trailing
commas, curly quotes, Markdown-wrapped links).

An unknown tool name is always rejected: a broken call must never be executed.
"""

from __future__ import annotations

import json
import re

_STRING_CLOSERS = ",:}]"

_DUPLICATED_LINK_RE = re.compile(r"\[(https?://[^\]\s]+)\]\((https?://[^)\s]+)\)")


def parse_arguments(arguments):
    """Normalize the arguments of one tool call into a Python object."""
    if isinstance(arguments, dict):
        return arguments
    if isinstance(arguments, str):
        try:
            return json.loads(arguments)
        except json.JSONDecodeError:
            return {"input": arguments}
    return {}


def _closes_string(text: str, index: int) -> bool:
    """Does this double quote really close a JSON string?

    After a real closing quote, only a comma, a colon, a closing brace/bracket
    or the end of the text may follow. Anything else means the model wrote a
    literal quote it forgot to escape (``"~/Desktop"``, ``echo "hi"``).
    """
    position = index + 1
    while position < len(text) and text[position] in " \t\r\n":
        position += 1
    return position >= len(text) or text[position] in _STRING_CLOSERS


def _extract_json_object(text: str):
    """Return the first balanced JSON object found in the text."""
    start = text.find("{")
    while start != -1:
        depth = 0
        in_string = False
        escaped = False
        for index in range(start, len(text)):
            char = text[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"' and _closes_string(text, index):
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return text[start : index + 1]
        return text[start:]
    return None


def _repair_json(text: str) -> str:
    """Fix the usual mistakes: unescaped quotes, raw newlines, trailing commas."""
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    out = []
    in_string = False
    escaped = False
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                out.append(char)
                escaped = False
            elif char == "\\":
                out.append(char)
                escaped = True
            elif char == '"':
                if _closes_string(text, index):
                    out.append(char)
                    in_string = False
                else:
                    out.append('\\"')
            elif char == "\n":
                out.append("\\n")
            elif char == "\r":
                out.append("\\r")
            elif char == "\t":
                out.append("\\t")
            else:
                out.append(char)
            continue
        if char == '"':
            in_string = True
            out.append(char)
        else:
            out.append(char)
    repaired = "".join(out)
    return re.sub(r",\s*([}\]])", r"\1", repaired)


def unwrap_links(text: str) -> str:
    """Turn ``[https://x](https://x)`` into ``https://x``.

    Gemini Web turns bare URLs into Markdown links that repeat the address;
    inside a tool argument (a curl command, for instance) that breaks it. Only
    links whose text is the URL itself are unwrapped.
    """

    def repl(match):
        left, right = match.group(1), match.group(2)
        return right if left.rstrip("/") == right.rstrip("/") else match.group(0)

    return _DUPLICATED_LINK_RE.sub(repl, text)


def loads_tolerant(text: str):
    """``json.loads`` with extraction and repair. Returns None if hopeless."""
    stripped = unwrap_links(text).strip()
    candidates = [stripped]
    extracted = _extract_json_object(stripped)
    if extracted and extracted != stripped:
        candidates.append(extracted)
    for candidate in candidates:
        for attempt in (candidate, _repair_json(candidate)):
            try:
                return json.loads(attempt)
            except json.JSONDecodeError:
                continue
    return None


def _is_whole_json(text: str) -> bool:
    """True if the answer is nothing but a JSON object (fences allowed)."""
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.strip("`").strip()
        if stripped.lower().startswith("json"):
            stripped = stripped[4:].strip()
    return stripped.startswith("{") and stripped.endswith("}")


def parse_tool_calls(text: str, allowed_names=None):
    """Extract tool calls from a text answer. Returns None if there are none."""
    if not text:
        return None

    payload = loads_tolerant(text)
    if payload is None:
        return None

    calls = None
    if isinstance(payload, dict):
        if isinstance(payload.get("tool_calls"), list):
            calls = payload["tool_calls"]
        elif isinstance(payload.get("tool_call"), dict):
            calls = [payload["tool_call"]]
        elif (
            "name" in payload
            and ("arguments" in payload or "parameters" in payload)
            and _is_whole_json(text)
        ):
            # Short form {"name":...,"arguments":...}: only when the whole
            # answer is that JSON, so a quoted example is never executed.
            calls = [payload]

    if not calls:
        return None

    normalized = []
    for call in calls:
        if not isinstance(call, dict):
            continue
        name = call.get("name") or call.get("tool") or call.get("function")
        arguments = call.get("arguments", call.get("parameters", call.get("args", {})))
        if isinstance(name, dict):  # {"function": {"name": ..., "arguments": ...}}
            arguments = name.get("arguments", arguments)
            name = name.get("name")
        if not isinstance(name, str) or not name:
            continue
        if allowed_names and name not in allowed_names:
            continue
        normalized.append({"name": name, "arguments": parse_arguments(arguments)})

    return normalized or None


def strip_tool_json(text: str) -> str:
    """Remove a ``{"tool_calls": ...}`` block left in clear text."""
    if '"tool_calls"' not in text and '"tool_call"' not in text:
        return text
    extracted = _extract_json_object(text)
    if not extracted:
        return text
    start = text.find(extracted)
    return (text[:start] + text[start + len(extracted) :]).strip()
