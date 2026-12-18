"""gemini-web — a local OpenAI-compatible API for Gemini Web.

This package replays an authenticated browser session against the internal
Gemini Web endpoint, so that Gemini can be used like a regular API model
without any API key.

Layout:
    cookies.py   import Google cookies from a browser profile
    client.py    low-level Gemini Web client (streaming, session rotation)
    tools.py     tolerant parsing of the tool-call JSON protocol
    prompts.py   compaction and prompt builders (full / router / continuation)
    backend.py   one shared Gemini session, one turn at a time
    server.py    the HTTP API (OpenAI-compatible)
    cleanup.py   remove local cookies and traces
"""

__version__ = "1.0.0"
