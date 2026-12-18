"""Prompt building, compaction and the "did it go off the rails?" heuristics.

Gemini Web is a chat model. To make it behave like the router of a coding
agent, the conversation is turned into a compact transcript, the tool protocol
is appended at the very end (the last thing the model reads), and several
safety nets detect the classic failure modes: a refusal ("I have no access to
a terminal"), a large code block pasted instead of a tool call, or a generic
transient error message.
"""

from __future__ import annotations

import hashlib
import json
import re

from .tools import parse_arguments, strip_tool_json

# Compaction: an agent system prompt is huge and drowns the instructions, so
# the total size is bounded and the tool protocol is always placed last.
MAX_PROMPT_CHARS = 60_000
MAX_SYSTEM_CHARS = 24_000
MAX_TOOL_RESULT_CHARS = 2_000
MAX_TOOL_CALL_CHARS = 1_500
KEEP_MESSAGES = 12

MAX_ACTION_ARGS_CHARS = 420
MAX_ACTION_RESULT_CHARS = 700
MAX_ACTIONS = 6

FALLBACK_MESSAGE = (
    "Gemini did not manage to produce a usable tool call (unreadable JSON). "
    "Rephrase the request, or split it into smaller steps."
)

_ARTIFACT_RE = re.compile(r"https?://googleusercontent\.com/\S+\s*")


def truncate(text: str, limit: int, marker="\n… [truncated]") -> str:
    """Cut `text` to `limit` characters, marking the cut."""
    if len(text) <= limit:
        return text
    return text[: max(0, limit - len(marker))] + marker


def content_to_text(content) -> str:
    """Accept a plain string or a list of OpenAI content parts."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        chunks = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                chunks.append(part.get("text", ""))
        return "\n".join(chunks)
    return ""


def clean_text(text: str) -> str:
    """Remove the artifacts (cards, images) Gemini inserts in the text."""
    from .tools import unwrap_links

    return unwrap_links(_ARTIFACT_RE.sub("", text)).strip()


def build_tool_prompt(tools, tool_choice=None) -> str:
    """Describe the tools and the calling protocol (placed at the prompt end)."""
    lines = [
        "## Tools available through the runner",
        "A separate runner executes these calls on the user's machine, with the "
        "user's permission. You never execute anything yourself.",
        "",
    ]
    for tool in tools:
        function = tool.get("function", {}) if isinstance(tool, dict) else {}
        name = function.get("name", "tool")
        description = (function.get("description") or "").strip().replace("\n", " ")
        parameters = function.get("parameters") or {"type": "object", "properties": {}}
        lines.append(f"- {name}: {description}")
        lines.append("  parameters: " + json.dumps(parameters, ensure_ascii=False))

    forced = str(tool_choice).lower() in ("required", "any") or isinstance(
        tool_choice, dict
    )

    lines.extend(
        [
            "",
            "## Output rules (strict)",
            "- If the request needs a tool (files, shell, builds, network, live "
            "data), reply with ONLY this JSON object and nothing else:",
            '  {"tool_calls":[{"name":"tool_name","arguments":{...}}]}',
            '- Never answer "I don\'t have access to tools / files / a terminal", '
            '"I cannot execute commands" or "in this discussion environment": you '
            "are connected to the runner through this JSON protocol. Those "
            "sentences are forbidden.",
            "- Never paste file contents in your reply. To create or modify a file, "
            "call the write/edit tool with the complete content as a JSON string, "
            "escaping newlines as \\n.",
            '- Inside JSON strings, escape every double quote as \\" — it is the '
            "most common parse error. In shell commands, prefer single quotes.",
            "- Do not wrap the JSON in Markdown fences and do not add prose around it.",
            "- If a tool returns an error, adapt and call another tool; never fall "
            "back to explaining that you cannot act.",
            "- If the transcript already contains the result you need, do NOT call "
            "the same tool again: write the final answer in plain text.",
            "- Only use the listed tool names, with arguments matching the schema.",
            "- If no tool is needed, reply normally in text.",
            "",
            'Replace "tool_name" with one of the names above, and "arguments" with '
            "the values required by its schema.",
        ]
    )
    if forced:
        lines.append("- You MUST call at least one tool in your next reply.")
    return "\n".join(lines)


def messages_to_prompt(messages, tools=None, tool_choice=None) -> str:
    """Turn the OpenAI history into a transcript Gemini can read.

    The tool protocol is added **at the end**: it is the last thing the model
    reads, so it weighs the most against a huge system prompt. The history is
    compacted (latest messages, truncated tool output) so the instructions do
    not get lost in an over-long context.
    """
    messages = messages or []
    system_blocks = []
    convo_blocks = []

    for message in messages:
        role = message.get("role", "user")
        text = content_to_text(message.get("content")).strip()

        if role == "system":
            if text:
                system_blocks.append(
                    "System instructions:\n" + truncate(text, MAX_SYSTEM_CHARS)
                )
            continue

        if role == "assistant":
            tool_calls = message.get("tool_calls")
            if tool_calls:
                calls = []
                for call in tool_calls:
                    function = call.get("function", {}) if isinstance(call, dict) else {}
                    calls.append(
                        {
                            "name": function.get("name", ""),
                            "arguments": parse_arguments(function.get("arguments")),
                        }
                    )
                payload = json.dumps({"tool_calls": calls}, ensure_ascii=False)
                convo_blocks.append(
                    "Assistant -> tool call(s):\n"
                    + truncate(payload, MAX_TOOL_CALL_CHARS)
                )
                continue
            if text:
                convo_blocks.append("Assistant:\n" + text)
            continue

        if not text:
            continue

        if role == "tool":
            label = message.get("name") or message.get("tool_call_id") or "tool"
            convo_blocks.append(
                f"Tool result ({label}):\n" + truncate(text, MAX_TOOL_RESULT_CHARS)
            )
        else:
            convo_blocks.append("User:\n" + text)

    dropped = 0
    if len(convo_blocks) > KEEP_MESSAGES:
        dropped = len(convo_blocks) - KEEP_MESSAGES
        convo_blocks = convo_blocks[-KEEP_MESSAGES:]

    tail = [build_tool_prompt(tools, tool_choice)] if tools else []

    def assemble() -> str:
        parts = list(system_blocks)
        if dropped:
            parts.append(f"[... {dropped} earlier message(s) omitted ...]")
        parts.extend(convo_blocks)
        parts.extend(tail)
        return "\n\n".join(parts)

    prompt = assemble()

    # Too long: sacrifice old messages first, then the system prompt.
    while len(prompt) > MAX_PROMPT_CHARS and len(convo_blocks) > 1:
        convo_blocks.pop(0)
        dropped += 1
        prompt = assemble()

    if len(prompt) > MAX_PROMPT_CHARS and system_blocks:
        excess = len(prompt) - MAX_PROMPT_CHARS
        limit = max(2_000, MAX_SYSTEM_CHARS - excess)
        system_blocks = [truncate(block, limit) for block in system_blocks]
        prompt = assemble()

    if len(prompt) > MAX_PROMPT_CHARS:
        # Last resort: cut the beginning, never the end (the protocol).
        prompt = "…\n" + prompt[len(prompt) - MAX_PROMPT_CHARS + 2 :]

    return prompt


# Classic derailments of Gemini Web when it steps out of its router role.
REFUSAL_RE = re.compile(
    r"(je\s+n['’]ai\s+pas\s+acc[eè]s"
    r"|je\s+ne\s+peux\s+pas\s+(?:ex[eé]cuter|acc[eé]der|lancer|compiler|écrire|ecrire)"
    r"|je\s+ne\s+suis\s+pas\s+en\s+mesure"
    r"|aucun\s+acc[eè]s"
    r"|pas\s+d['’]acc[eè]s\s+à\s+un\s+outil"
    r"|cet\s+environnement\s+de\s+discussion"
    r"|i\s+do\s*n?['’]?t\s+have\s+access"
    r"|i\s+can['’]?t\s+(?:execute|run|access|write|create)"
    r"|i\s+cannot\s+(?:execute|run|access|write|create)"
    r"|i\s+do\s*n?['’]?t\s+have\s+the\s+(?:ability|tools?)"
    r"|as\s+an\s+ai\b"
    r"|en\s+tant\s+qu['’]ia\b"
    r"|je\s+suis\s+un\s+mod[eè]le)",
    re.IGNORECASE,
)

FILE_INTENT_RE = re.compile(
    r"\b(cr[eé]e[rz]?|cr[eé]er|écris|ecris|écrire|ecrire|modifie[rz]?|"
    r"enregistre[rz]?|write|create|edit|save|fichier|file|dossier|folder)\b",
    re.IGNORECASE,
)

# Generic messages Gemini Web returns when the request failed server-side (often
# after a very large generation or under load). They must never be presented to
# the user as a final answer.
TRANSIENT_ERROR_RE = re.compile(
    r"(i\s+seem\s+to\s+be\s+encountering\s+an\s+error"
    r"|something\s+went\s+wrong"
    r"|an\s+error\s+(?:occurred|has\s+occurred)"
    r"|je\s+(?:semble\s+)?rencontre\s+une\s+erreur"
    r"|une\s+erreur\s+s['’]est\s+produite"
    r"|try\s+again\s+in\s+a\s+moment"
    r"|réessayez\s+plus\s+tard)",
    re.IGNORECASE,
)


def _has_long_code_block(text: str, min_lines: int = 8) -> bool:
    for block in re.findall(r"```[A-Za-z0-9_+-]*\n(.*?)```", text, re.S):
        if block.count("\n") >= min_lines:
            return True
    return False


def should_retry(answer: str, user_text: str, tool_names) -> bool:
    """Should the request be replayed in router mode?

    Only an actual derailment triggers a retry: an explicit refusal, a large
    block of code pasted while a write tool exists, or an unreadable tool call.
    A normal text answer therefore costs no extra round trip.
    """
    if not answer or not answer.strip():
        return True
    if REFUSAL_RE.search(answer):
        return True
    if '"tool_calls"' in answer or '"tool_call"' in answer:
        # The model tried to call a tool but the JSON is unusable.
        return True
    can_write = bool({"write", "edit", "create_file", "apply_patch"} & set(tool_names or ()))
    if can_write and _has_long_code_block(answer) and FILE_INTENT_RE.search(user_text or ""):
        return True
    return False


def build_router_prompt(tools, tool_choice, messages, note=None) -> str:
    """Short fallback prompt: only the tool-call decision.

    Used when the first answer produced no usable call. The huge system prompt
    and the long history are dropped: only the tools, the latest request and
    the latest results remain, which puts the model back in its router role.

    `note` adds a correction instruction (previous JSON was invalid).
    """
    user_text = last_user_text(messages)

    recent_results = []
    for message in reversed(messages or []):
        if message.get("role") != "tool":
            continue
        text = content_to_text(message.get("content")).strip()
        if text:
            label = message.get("name") or "tool"
            recent_results.append(f"{label}: " + truncate(text, 600))
        if len(recent_results) >= 3:
            break
    recent_results.reverse()

    lines = [
        "You are a tool router for an automated coding agent. A runner executes "
        "your calls on the user's machine. You never act yourself, and you never "
        "claim that you have no access to tools, files or a shell.",
        "",
        "Available tools:",
    ]
    for tool in tools:
        function = tool.get("function", {}) if isinstance(tool, dict) else {}
        name = function.get("name", "tool")
        description = (function.get("description") or "").strip().replace("\n", " ")
        parameters = function.get("parameters") or {"type": "object", "properties": {}}
        lines.append(f"- {name}: {description}")
        lines.append("  parameters: " + json.dumps(parameters, ensure_ascii=False))

    lines.extend(["", "User request:", user_text or "(see conversation)"])

    if recent_results:
        lines.append("")
        lines.append("Latest tool output:")
        lines.extend(recent_results)

    lines.extend(
        [
            "",
            "Reply with ONLY the JSON call for the next action:",
            '{"tool_calls":[{"name":"tool_name","arguments":{...}}]}',
            '- Escape every double quote inside JSON strings as \\" ; in shell '
            "commands prefer single quotes.",
            "If the task is already finished, reply in plain text with the final "
            "answer instead.",
        ]
    )
    if note:
        lines.extend(["", note])
    forced = str(tool_choice).lower() in ("required", "any") or isinstance(
        tool_choice, dict
    )
    if forced:
        lines.append("You MUST call at least one tool.")
    return "\n".join(lines)


def _summarize_arguments(arguments, limit=200) -> str:
    """Short version of the arguments: large contents become "<N chars>".

    Without this, a 15,000-character `write` truncated to 400 makes the model
    believe the file is a draft, and it rewrites it in a loop.
    """
    parsed = parse_arguments(arguments)
    if not isinstance(parsed, dict):
        return truncate(str(parsed), limit)

    short = {}
    for key, value in parsed.items():
        if isinstance(value, str) and len(value) > limit:
            short[key] = f"<{len(value)} chars>"
        elif isinstance(value, (dict, list)):
            dumped = json.dumps(value, ensure_ascii=False)
            short[key] = f"<{len(dumped)} chars json>" if len(dumped) > limit else value
        else:
            short[key] = value
    return json.dumps(short, ensure_ascii=False)


def _tool_actions(messages):
    """(tool call, result) pairs actually present in the history."""
    pending = {}
    actions = []
    for message in messages or []:
        for call in message.get("tool_calls") or []:
            if not isinstance(call, dict):
                continue
            function = call.get("function") or {}
            pending[call.get("id") or ""] = function
        if message.get("role") != "tool":
            continue
        function = pending.get(message.get("tool_call_id") or "") or {}
        name = function.get("name") or message.get("name") or "tool"
        arguments = _summarize_arguments(function.get("arguments"))
        result = content_to_text(message.get("content")).strip()
        actions.append(
            f"- {name}({arguments})"
            f"\n  result: {truncate(result, MAX_ACTION_RESULT_CHARS)}"
        )
    return actions[-MAX_ACTIONS:]


def build_continuation_prompt(tools, tool_choice, messages, user_text=None) -> str:
    """Follow-up prompt: the agent already acted, it must decide what is next.

    Used as soon as a tool result is in the history. The huge system prompt is
    deliberately dropped: it is what drives Gemini towards "I have no access to
    a terminal". The request, the tools and a compact trace of the actions
    already executed are kept, so the model continues instead of starting over
    or copying code into the chat.
    """
    if user_text is None:
        user_text = last_user_text(messages)
    actions = _tool_actions(messages)

    lines = [
        "You are the tool router of an automated coding agent, in the middle of a "
        "task. A runner already executed the actions listed below on the user's "
        "machine: their results are real. You never act yourself and you never "
        "claim that you have no access to tools, files or a shell.",
        "",
        "Available tools:",
    ]
    for tool in tools or []:
        function = tool.get("function", {}) if isinstance(tool, dict) else {}
        name = function.get("name", "tool")
        description = (function.get("description") or "").strip().replace("\n", " ")
        parameters = function.get("parameters") or {"type": "object", "properties": {}}
        lines.append(f"- {name}: {description}")
        lines.append("  parameters: " + json.dumps(parameters, ensure_ascii=False))

    lines.extend(["", "User request:", user_text or "(see conversation)"])

    if actions:
        lines.extend(
            [
                "",
                "Actions already executed (oldest first). Do not run one of them "
                "again with the same arguments:",
            ]
        )
        lines.extend(actions)

    lines.extend(
        [
            "",
            "Decide the single next action.",
            "- If the user request is already satisfied by the results above, reply "
            "in plain text with the final answer and no JSON at all.",
            "- Otherwise reply with ONLY this JSON object:",
            '  {"tool_calls":[{"name":"tool_name","arguments":{...}}]}',
            "- Never paste file contents in your reply; use write or edit.",
            '- Escape every double quote inside JSON strings as \\" ; in shell '
            "commands prefer single quotes.",
            "- Never answer that you lack access, a terminal, or tools.",
        ]
    )
    forced = str(tool_choice).lower() in ("required", "any") or isinstance(
        tool_choice, dict
    )
    if forced:
        lines.append("- You MUST call at least one tool.")
    return "\n".join(lines)


def last_user_text(messages) -> str:
    """Text of the last user message."""
    for message in reversed(messages or []):
        if message.get("role") == "user":
            text = content_to_text(message.get("content")).strip()
            if text:
                return text
    return ""


def message_key(message) -> str:
    """Stable fingerprint of a message, to detect history continuity."""
    parts = [str(message.get("role") or "")]
    text = content_to_text(message.get("content"))
    parts.append(hashlib.sha1(text.encode("utf-8", "replace")).hexdigest())
    for call in message.get("tool_calls") or []:
        function = call.get("function", {}) if isinstance(call, dict) else {}
        arguments = function.get("arguments")
        if not isinstance(arguments, str):
            arguments = json.dumps(arguments, sort_keys=True, ensure_ascii=False)
        digest = hashlib.sha1(arguments.encode("utf-8", "replace")).hexdigest()
        parts.append(f"call:{function.get('name')}:{digest}")
    if message.get("tool_call_id"):
        parts.append("id:" + str(message["tool_call_id"]))
    return "|".join(parts)


def new_messages(messages, skip: int):
    """Non-system messages beyond the first `skip` ones (the history tail)."""
    seen = 0
    delta = []
    for message in messages:
        if message.get("role") == "system":
            continue
        seen += 1
        if seen > skip:
            delta.append(message)
    return delta


def final_content(answer: str) -> str:
    """Text returned to the client: never the tool protocol in clear."""
    text = strip_tool_json(clean_text(answer))
    return text or FALLBACK_MESSAGE
