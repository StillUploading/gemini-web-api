> [!CAUTION]
> **Unofficial, unsupported, and very likely a breach of the Google Terms of
> Service.** This project is not affiliated with Google. Using it can get your
> Google account suspended, and it can stop working at any time. Never share
> `cookies.txt`: a session cookie grants full access to the account it belongs
> to. Read the [Legal notice](#legal-notice) before using it.

# gemini-web-api

**English** | [Français](readme-fr.md)

Use **Gemini on gemini.google.com as an OpenAI-compatible API**, locally, with
no API key and no third-party dependency.

`gemini-web-api` replays an authenticated browser session against the internal
Gemini Web endpoint and exposes it over HTTP in the OpenAI format, so any client
that speaks OpenAI (the official SDKs, OpenCode, LangChain, a shell script…) can
talk to Gemini. **OpenCode is supported out of the box**: see
[Use with OpenCode](#use-with-opencode). It also ships with a small
command-line chat client.

---

## Why

The official Gemini API needs a key, quota and billing. The web interface does
not: you are already signed in. This project turns that already-signed-in
session into an API. The only "credential" is the cookie jar of your browser,
imported automatically at every start.

## Legal notice

**Using this project very likely breaches the Google Terms of Service and can
get your Google account suspended.** Never share `cookies.txt`: a session cookie
grants full access to the account it belongs to.

This project is **not affiliated with, endorsed by, or supported by Google**.
It works by replaying an authenticated browser session against a private Google
endpoint. As such:

- It is **not an official API** and is covered by no Google agreement.
- Using it **very likely breaches the Google Terms of Service**, which prohibit
  automated access, extraction and reverse engineering of the service. Those
  terms are a contract, not a law: the usual consequence is **suspension or
  termination of the Google account**, not prosecution.
- **Never share `cookies.txt`.** A Google session cookie grants full access to
  the account it belongs to. Sharing, publishing or selling one is unauthorised
  access to an information system, and is a criminal offence in most
  jurisdictions.
- Do not resell access, do not run it as a service for third parties, and never
  use an account you do not own.
- The endpoint is private and undocumented: it can change or stop working at
  any moment, without notice.

You are responsible for how you use this software. If your situation is unclear,
in particular for professional or commercial use, ask a lawyer.

## Features

- **No API key, no install**: Python standard library only, no `pip install`.
- **Automatic cookies**: reads `cookies.sqlite` from Zen, Firefox, LibreWolf,
  Waterfox or Floorp (Linux, macOS, Windows), even while the browser is open.
- **Session that lasts**: refreshes `__Secure-1PSIDTS` through
  `accounts.google.com/RotateCookies`, and re-imports the cookies automatically
  if the session is refused.
- **OpenAI-compatible HTTP API**: `/v1/models` and `/v1/chat/completions`,
  JSON and SSE streaming.
- **Tool calling**: OpenAI `tools` are supported through a text protocol with
  tolerant JSON parsing, a router retry and a continuation prompt.
- **Conversation continuity**: follow-up requests continue the same Gemini
  chat instead of creating a new one in the web UI.
- **Bounded prompts**: automatic compaction so the instructions are never
  drowned in a huge agent system prompt.
- **Privacy first**: cookie files are mode `600`, never logged, and the CORS
  policy only allows local origins.

## Requirements

- **Python 3.10+**
- A **Firefox-family browser** signed in to <https://gemini.google.com>
  (Zen, Firefox, LibreWolf, Waterfox or Floorp)

> Chrome, Edge and Chromium are **not** supported: they encrypt the cookie
> database, and decrypting it would require the OS keyring.

## Quick start

### Linux / macOS

```bash
git clone https://github.com/StillUploading/gemini-web-api gemini-web-api
cd gemini-web-api

./chat.sh "Explain black holes in simple terms"
```

### Windows

```bat
git clone https://github.com/StillUploading/gemini-web-api gemini-web-api
cd gemini-web-api

chat.bat "Explain black holes in simple terms"
```

That is all. On first run the cookies are imported from the browser, the
session is prepared, and the answer is streamed to the terminal.

### Run the API instead

```bash
./serve.sh          # http://127.0.0.1:8765/v1
./serve.sh --port 9000
```

```bat
serve.bat
serve.bat --port 9000
```

## Use with OpenCode

OpenCode is the main target: with this project, Gemini Web appears as a normal
model, with no API key and no plugin, and tool calling works.

Start the API, then add the provider to `~/.config/opencode/opencode.jsonc`,
next to your existing providers:

```jsonc
"providers": {
  "gemini-web": {
    "name": "Gemini Web (local)",
    "package": "@opencode/ai/providers/openai-compatible",
    "settings": {
      "baseURL": "http://127.0.0.1:8765/v1",
      "apiKey": "local"
    },
    "models": {
      "gemini-web": { "name": "Gemini Web" }
    }
  }
}
```

Then pick `gemini-web/gemini-web` in `/models`. OpenCode reloads the config
live, so there is nothing to restart.

On an older OpenCode that still uses the V1 shape, write the same entry under
`"provider"` with `npm`, `options` and `models.<id>.id` instead of
`providers`, `package`, `settings` and `modelID`.

## Command-line client

Interactive mode:

```bash
./chat.sh
# You > hello
# Gemini > ...
```

| Command | Effect |
|---|---|
| `/new` | start a new conversation |
| `/id` | show the conversation identifiers |
| `/help` | help |
| `/quit` | quit (or Ctrl+D) |

One-shot mode:

```bash
./chat.sh "Summarise the CAP theorem in three lines"
```

The context is kept between messages of the same session (`cid` / `rid` are
updated on every answer), so you can actually converse.

## HTTP API

| Endpoint | Description |
|---|---|
| `GET /health` | server status |
| `GET /v1/models` | lists the `gemini-web` model |
| `POST /v1/chat/completions` | JSON or SSE streaming completion |

### curl

```bash
curl -s http://127.0.0.1:8765/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{
        "model": "gemini-web",
        "messages": [{"role": "user", "content": "Hello!"}]
      }'
```

### OpenAI Python SDK

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8765/v1", api_key="local")

for chunk in client.chat.completions.create(
    model="gemini-web",
    messages=[{"role": "user", "content": "Write a haiku about Unix."}],
    stream=True,
):
    print(chunk.choices[0].delta.content or "", end="")
```

### OpenCode

See [Use with OpenCode](#use-with-opencode).

## How it works

1. **Cookies**: `gemini_web/cookies.py` copies the browser's `cookies.sqlite`
   (with its WAL journal), keeps only the cookies sent to `gemini.google.com`,
   and writes them to `cookies.txt` (mode `600`).
2. **Tokens**: the client loads `/app` with those cookies and extracts the
   `SNlM0e` access token, the `FdrFJe` session id and the `cfb2h` build label.
3. **Streaming**: the message is posted to the internal `StreamGenerate`
   endpoint as a positional JSON array; the answer is decoded line by line as
   it arrives.
4. **Continuity**: `cid` / `rid` from the previous answer are reused to keep
   the same conversation.

## Tool calling

Gemini Web is a chat model, not a function-calling model. Tools are therefore
emulated through a text protocol: the tools are described to Gemini, which must
reply with a single JSON object:

```json
{"tool_calls":[{"name":"write","arguments":{"path":"a.txt","content":"hi"}}]}
```

The answer is converted into real OpenAI `tool_calls` (with
`finish_reason: "tool_calls"`), including in streaming mode.

### The five guardrails

| Guardrail | What it solves |
|---|---|
| **Continuation prompt** | A full agent system prompt makes Gemini answer "I have no access to a terminal" and paste code instead of calling a tool. Once a tool result exists, the system prompt is dropped for a short prompt: tools, user request, and a trace of past actions. |
| **Protocol at the end** | The tool block is appended after the transcript, so it is not drowned in a large system prompt. |
| **Compaction** | Only the last 12 messages are kept, tool results are truncated to 2 000 chars, and the total is capped at 60 000 chars, dropping old messages first, never the protocol. |
| **Tolerant parsing** | Markdown fences, JSON buried in prose, raw newlines, **unescaped double quotes**, trailing commas, curly quotes and Markdown-wrapped links are all accepted. Unknown tool names are rejected. |
| **Targeted router retry** | On an explicit refusal or pasted code, a short second request (tools + last request + last results, no system prompt) is sent to get the call. A normal text answer triggers nothing, so there is no added latency. |

Measured on a real OpenCode request (three attempts per variant):

| Prompt sent to Gemini | Tool call obtained |
|---|---|
| full system prompt (24 000 chars) | 0/3 |
| no system prompt, full transcript | 2/3 |
| **continuation prompt** | **3/3** |

### Limitations

Gemini remains a chat model. On unusual requests it can still drift; the retry
recovers most of the cases. Streaming is buffered when tools are present,
because the call must be detected before anything is sent to the client.

## Project layout

```
gemini-web-api/
├── chat.sh    chat.bat     launchers (Unix + Windows)
├── serve.sh   serve.bat
├── cleanup.sh cleanup.bat
├── gemini_web/             the package
│   ├── __init__.py
│   ├── config.py           shared paths and defaults
│   ├── log.py              one-line logging
│   ├── cookies.py          browser cookie import
│   ├── client.py           Gemini Web client + CLI
│   ├── tools.py            tolerant tool-call JSON parsing
│   ├── prompts.py          compaction and prompt builders
│   ├── backend.py          shared session, one turn at a time
│   ├── server.py           OpenAI-compatible HTTP API
│   └── cleanup.py          remove cookies and local traces
├── tests/                  unit tests (stdlib unittest)
├── .gitignore
├── README.md               English
└── readme-fr.md            French
```

## Options

### Client (`./chat.sh`)

| Option | Description |
|---|---|
| `--cookies FILE` | cookie file (default: `cookies.txt`) |
| `--lang LANG` | answer language (default: `en`) |
| `--new` | force a new conversation |
| `--timeout SECONDS` | network timeout (default: 180) |
| `--no-browser` | do not read the cookies from the browser |
| `--no-rotate` | do not refresh the session via RotateCookies |
| `--import-har HAR` | import the cookies from a HAR capture, then exit |

### Server (`./serve.sh`)

| Option | Description |
|---|---|
| `--host ADDR` | bind address (default: `127.0.0.1`) |
| `--port PORT` | port (default: `8765`) |
| `--cookies FILE` | cookie file (default: `cookies.txt`) |
| `--lang LANG` | answer language (default: `en`) |
| `--timeout SECONDS` | Gemini timeout (default: 300) |
| `--no-browser` | do not read the cookies from the browser |
| `--no-rotate` | do not refresh the session |
| `--no-reuse` | new Gemini chat for every request (legacy behaviour) |
| `--api-key KEY` | require this API key on every request (optional) |

### Environment

| Variable | Description |
|---|---|
| `GEMINI_DUMP_DIR` | if set, every request body is dumped there as JSON (mode `600`; debugging; these dumps contain the full conversation) |
| `GEMINI_WEB_API_KEY` | same as `--api-key` |

## Security and privacy

**The cookie jar is your Google account.** `__Secure-1PSID` is not a
Gemini-specific token: it grants access to the signed-in account. Treat
`cookies.txt` as a password.

What the project does about it:

- `cookies.txt` is written with mode `600` and listed in `.gitignore`.
- No cookie value is ever printed or logged: only counts and paths.
- Cookies are only sent to `gemini.google.com` and, for rotation,
  `accounts.google.com`.
- **CORS** only allows local origins (`localhost`, `127.0.0.1`, `::1`). With
  `Access-Control-Allow-Origin: *`, any website you visit could have driven your
  session through `127.0.0.1:8765`.
- The HTTP API has **no authentication by default**: it is bound to
  `127.0.0.1` by default. Do not expose it on a public interface. Set
  `--api-key` (or `GEMINI_WEB_API_KEY`) to require a key; clients then send
  `Authorization: Bearer KEY` or `X-API-Key: KEY`.
- Requests with a foreign `Host` header are rejected while bound to loopback
  (DNS-rebinding protection), request bodies are capped at 10 MB, and `cookies.txt`
  is written atomically with owner-only permissions when supported.
- If you publish this project, make sure `cookies.txt`, `*.har` and `.cache/`
  never enter the repository. They are in `.gitignore`, and
  `./cleanup.sh --verify` checks that nothing is left.

## Cleaning up

Remove the imported cookies and every local trace (logs, caches, temporary
database copies, and optionally your shell history):

```bash
./cleanup.sh --dry-run     # show what would be removed
./cleanup.sh               # remove, after confirmation
./cleanup.sh --history     # also scrub the shell history
./cleanup.sh --verify      # confirm that nothing is left
```

```bat
cleanup.bat --dry-run
cleanup.bat --history
cleanup.bat --verify
```

Two things to keep in mind:

- Deleting the cookies **does not revoke the session** on Google's side. To cut
  it for real, sign out of gemini.google.com or revoke the device at
  <https://myaccount.google.com/deviceactivity>.
- On the next start the cookies are imported from the browser again, by design.
  Use `--no-browser` if that is not what you want.

## Windows notes

- Use the `*.bat` launchers at the project root; they call `python -m gemini_web.*`.
- Cookie import supports Firefox, Zen, LibreWolf, Waterfox and Floorp profiles
  under `%APPDATA%`.
- `chmod 600` has no effect on Windows; the file inherits the permissions of
  your user profile directory (normally readable only by you).
- If `python` is not on your `PATH`, install Python 3.10+ and tick
  *"Add Python to PATH"*.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `No profile contains a signed-in Google session` | Sign in to gemini.google.com in Zen/Firefox, then retry. |
| `HTTP 302` to the login page | The browser session is signed out; sign in again, the import will redo itself. |
| The browser is in a private window / container tab | Those cookies are deliberately ignored. Use a normal tab. |
| `Session refused (HTTP 403)` | The token expired. Restart; the cookies are re-imported automatically. |
| Gemini answers "I have no access to a terminal" | Known drift. The router retry usually recovers; if not, rephrase or split the task. |
| Nothing works after an update | Run `./cleanup.sh` then retry, so no stale cookie file is reused. |

## Development

No dependency to install. Run the test suite from the project root:

```bash
python3 -m unittest discover -s tests -t .
```

The tests cover the tolerant JSON parsing, prompt compaction, the derailment
heuristics, cookie filtering, HTTP validation and security, client retries and
private file writes.

## License

[MIT](LICENSE) © 2026 StillUploading. Provided "as is", without warranty of
any kind. See the [Legal notice](#legal-notice): this project is unofficial,
not affiliated with Google, and unsupported.
