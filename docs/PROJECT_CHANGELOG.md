# Project Changelog

This document records the initial state of the project, every feature added
incrementally, the technical changes made, and the business value each change
delivers.

---

## Initial State (as cloned)

### Architecture overview

The project is a **FastAPI server** that bridges MeetingBaas (a meeting-bot
platform) with a local AI pipeline powered by Pipecat. When a user sends a POST
request to `/bots`, the server:

1. Calls the MeetingBaas API to deploy a headless Chrome bot into a video meeting
2. Provides a WebSocket URL for MeetingBaas to stream audio to
3. Spawns a Pipecat subprocess that connects to that WebSocket, transcribes
   audio with Whisper, generates responses with an LLM, and speaks them back
   via TTS

```
User → POST /bots → MeetingBaas API → bot joins meeting
MeetingBaas ←→ /ws/{client_id} ←→ Pipecat subprocess
                                   ├── Whisper STT
                                   ├── Ollama LLM
                                   └── Kokoro TTS
```

### What was broken

| Problem | Root cause |
|---|---|
| `'poetry' is not recognized` | Poetry not in Windows PATH after Microsoft Store Python install |
| `Could not import module "api"` | `api.py` entry point was missing entirely |
| Bot creation returned 401 | Code used MeetingBaas v1 endpoints which required a legacy key |
| `'ngrok' is not recognized` | ngrok CLI not installed; only the Python SDK was available |
| Kokoro TTS model missing | 310 MB model file never downloaded |
| No state persistence | Restarting the server lost all active bot records |
| No summaries | Conversation transcripts were never saved |

---

## Features Added

---

### 1. `api.py` entry point

**What was missing:** Uvicorn and the Poetry script (`poetry run api`) both
expected an `api:app` module but the file did not exist.

**What was built:** `api.py` re-exports the FastAPI `app` object from
`app/__init__.py` and provides a `start_server()` function that satisfies the
`api:start_server` Poetry script entry point.

**Technical detail:** FastAPI apps are typically run with
`uvicorn api:app --port 7014`. The `api` in that string is the Python module
name, which must be importable at runtime. The file was added at the project
root so the module resolves correctly regardless of working directory.

**Business value:** The server can now be started with a single command. Without
this file, the project was completely non-functional.

---

### 2. ngrok tunnel (`scripts/start_tunnel.py`)

**What was missing:** MeetingBaas needs to open a WebSocket connection to the
local server. That requires a public HTTPS/WSS URL — a localhost URL is
unreachable from MeetingBaas's servers.

**What was built:** `scripts/start_tunnel.py` uses the `ngrok` Python SDK to
forward port 7014 to a public HTTPS endpoint. It detects if a tunnel is already
running (avoiding the "endpoint already online" error) and prints the public URL
to paste into `.env` as `BASE_URL`.

**Technical detail:** The ngrok Python SDK (`ngrok.forward(7014, ...)`) is used
instead of the CLI, which avoids PATH and installation issues on Windows. The
script reads `NGROK_AUTHTOKEN` from `.env` and keeps the tunnel alive in a loop.
WebSocket URLs are derived from `BASE_URL` in `utils/ngrok.py` by replacing
`https://` with `wss://`.

**Business value:** The bot can now join real video meetings. Without the tunnel,
MeetingBaas has no way to stream audio to the local server.

---

### 3. MeetingBaas API v2 migration

**What was broken:** The codebase targeted `https://api.meetingbaas.com/bots`
(v1). MeetingBaas retired v1 and all requests returned a 401 error.

**What was built:** `scripts/meetingbaas_api.py` was rewritten to use:
- `POST https://api.meetingbaas.com/v2/bots` for bot creation (expects 201)
- `POST https://api.meetingbaas.com/v2/bots/{id}/leave` for removal
- New v2 request schema: `streaming_config` with `input_url`, `output_url`, and
  `audio_frequency` as an integer (e.g. `16000`) instead of a string (`"16khz"`)
- Response parsing updated: bot ID lives at `response.data.bot_id`

**Technical detail:** The v2 API requires the streaming audio frequency as a
plain integer (Hz) while the internal codebase uses strings like `"16khz"`. A
`freq_map` converts between them. The `streaming_config` field names also
changed from `input`/`output` to `input_url`/`output_url`.

**Business value:** Bot creation now works with current MeetingBaas accounts.
The v1 endpoints are no longer accessible to new users.

---

### 4. WebSocket reconnect resilience

**What was broken:** MeetingBaas connects to the `/ws/{client_id}` WebSocket
after the bot joins. While Pipecat loads its AI models (~40 seconds first run),
MeetingBaas times out and closes the connection. The server's `finally` block
then deleted `MEETING_DETAILS[client_id]` and killed the Pipecat process. Every
subsequent reconnect attempt failed with "No meeting details found".

Three compounding bugs were identified and fixed:

**Bug 1 — MEETING_DETAILS wiped on disconnect** (`app/websockets.py`)  
The `finally` block removed the bot's entry from `MEETING_DETAILS` on any
WebSocket close, including temporary timeouts. Fixed by removing the `.pop()`
call. Cleanup now only happens in `DELETE /bots/{id}`.

**Bug 2 — Pipecat process killed on disconnect** (`app/websockets.py`)  
The `finally` block terminated the Pipecat subprocess on every disconnect.
Fixed by keeping the process alive unless it has already exited on its own. The
process is only explicitly killed by `DELETE /bots/{id}`.

**Bug 3 — `mark_closing` never reset on reconnect** (`core/router.py`)  
`message_router.mark_closing(client_id)` silently dropped all audio after a
disconnect. The `closing_clients` set had no removal path. Fixed by adding
`unmark_closing()` and calling it at the top of `websocket_endpoint` when a
client reconnects.

**Business value:** The bot reliably joins meetings even when Pipecat takes time
to load its models on first use. Previously every bot attempt failed.

---

### 5. Kokoro TTS model integrity + re-download

**What was broken:** The Kokoro ONNX model file
(`~/.cache/kokoro-onnx/kokoro-v1.0.onnx`) had been partially downloaded (87 MB
of the expected 310 MB), producing an `InvalidProtobuf` error every time the
TTS service initialised. The bot joined meetings silently but never spoke.

**What was built:** The corrupted file was deleted and Pipecat's built-in
downloader (`pipecat.services.kokoro.tts._ensure_model_files`) was used to
fetch the complete model from GitHub Releases.

**Technical detail:** `kokoro_onnx` does not auto-download the model — it raises
`FileNotFoundError` if the path is missing. Pipecat's `KokoroTTSService` wraps
this with a downloader. A corrupted partial file bypasses the "missing" check
but fails at ONNX model parsing time with `InvalidProtobuf`.

**Business value:** The bot now speaks. This was the final blocker for end-to-end
voice functionality.

---

### 6. Meeting summary service (`app/services/summary_service.py`)

**What was missing:** After a meeting ended, the conversation was discarded.
There was no record of what was discussed.

**What was built:** A new service module that:
- Saves the full conversation to `summaries/<bot_id>.json` when the Pipecat
  pipeline exits (in the `finally` block of `scripts/meetingbaas.py`)
- Calls Ollama to generate a post-meeting summary
- Exposes `GET /summaries` and `GET /summaries/{bot_id}` API endpoints

**Technical detail:** The Pipecat `LLMContext` object holds all `{role, content}`
messages accumulated during the session. On pipeline exit the `finally` block
reads `context.messages`, filters to `user`/`assistant` roles, and passes them
to `save_conversation_and_summarize()`. Ollama is called at `/api/generate` with
a structured prompt asking for topics, decisions, and action items.

**Business value:** Meeting outcomes are preserved and searchable. The bot
becomes a passive note-taker even when not directly addressed.

---

### 7. Webhook event persistence

**What was missing:** MeetingBaas sends HTTP webhook callbacks for events like
`bot.joined`, `bot.left`, and `bot.completed` (which includes recording and
transcription URLs). These events were acknowledged but immediately discarded.

**What was built:** The `POST /webhook` handler now calls
`summary_service.record_webhook_event()` to append each event to the bot's
`summaries/<bot_id>.json` file. On `bot.completed`, the recording URL and
MeetingBaas-generated transcription URL are extracted and stored at the top
level for easy access.

**Technical detail:** Webhook events arrive at the publicly accessible
`BASE_URL/webhook` endpoint. The `bot_id` is extracted from `data.bot_id` in
the payload. Events are stored under a `webhook_events` array in the summary
file, each stamped with `received_at`.

**Business value:** Recording links and MeetingBaas transcriptions are
automatically captured without any manual retrieval. The full meeting audit trail
(join, activity, completion, recording) is stored in one file.

---

### 8. `MEETING_DETAILS` persistence (`core/connection.py`)

**What was missing:** The global `MEETING_DETAILS` dictionary was in-memory.
Any server restart (e.g. to deploy a code fix while a meeting was in progress)
lost all active bot records, causing "No meeting details found" errors on
reconnect.

**What was built:** `MEETING_DETAILS` was replaced with a
`_PersistentMeetingDetails` class that behaves identically to a dict but
automatically:
- Loads existing records from `meeting_details.json` on server startup
- Writes back to `meeting_details.json` on every `__setitem__` and `pop`

**Technical detail:** The class uses `__setitem__`, `__getitem__`, `__contains__`,
`__iter__`, `items()`, and `pop()` to proxy all dict operations while
transparently reading/writing a JSON file. `PIPECAT_PROCESSES` (subprocess
handles) is intentionally kept in-memory only because subprocess handles cannot
be serialised or re-attached after a restart.

**Business value:** The server can be restarted for maintenance or code updates
without abandoning in-progress meetings. Bot state survives restarts.

---

### 9. Structured transcript output

**What was missing:** The saved transcript was a flat array of `{role, content}`
pairs with a single free-text summary blob. This was not machine-readable and
required manual parsing to extract action items or decisions.

**What was built:**
- `generate_structured_summary()` in `summary_service.py` prompts Ollama with
  `"format": "json"` to return a structured object with five sections
- `save_conversation_and_summarize()` stores both the structured summary and a
  numbered `transcript` array alongside the raw `conversation` for backward
  compatibility

**Output shape:**
```json
{
  "transcript": [
    { "turn": 1, "speaker": "Human", "content": "..." },
    { "turn": 2, "speaker": "Bot",   "content": "..." }
  ],
  "structured_summary": {
    "overview":      "One paragraph summary",
    "key_points":    ["..."],
    "action_items":  ["..."],
    "decisions":     ["..."],
    "next_steps":    ["..."]
  }
}
```

**Technical detail:** Ollama's JSON mode (`"format": "json"`) instructs the model
to constrain its output to valid JSON. If the model still returns free text
(which can happen with smaller models), the service catches the `JSONDecodeError`
and wraps the raw text in the `overview` field, leaving the arrays empty rather
than crashing.

**Business value:** Downstream systems (dashboards, CRM integrations, task
managers) can consume meeting output programmatically without parsing free text.
Action items can be automatically pushed to project management tools.

---

### 10. Live transcript API

**What was missing:** The conversation transcript was only available after the
meeting ended. There was no way to query what had been discussed while the
meeting was still running.

**What was built:**
- A background `asyncio` task in `scripts/meetingbaas.py` polls
  `context.messages` every 5 seconds. When the message count changes, it writes
  the current turns to `summaries/<bot_id>.live.json`
- A new `GET /transcript/live/{bot_id}` endpoint in `app/routes.py` reads and
  returns that file
- The live file is deleted when the final summary is written at meeting end

**Technical detail:** The background task runs concurrently with the Pipecat
pipeline using `asyncio.create_task`. It accesses `context.messages` directly
(the same `LLMContext` object the pipeline uses) without any locking — reads are
safe because Python's GIL prevents torn reads of list references, and the task
only reads, never writes, the context. The task is cancelled in the `finally`
block before the final summary is saved.

**Limitation:** The live file updates after each full LLM round-trip (human
speaks → Whisper transcribes → LLM responds → TTS plays → file updates). There
is a delay of one full exchange before a turn appears. This is acceptable for
between-turn querying.

**Business value:** External systems can monitor meeting progress in near
real-time. Use cases include live dashboards, manager observation without being
in the meeting, and automated alerts when specific topics are mentioned.

---

## Current Architecture

```
┌─────────────────────────────────────────────────────────────┐
│  FastAPI Server  (api.py → app/main.py)                     │
│                                                             │
│  POST /bots         ──► MeetingBaas v2 API                  │
│  DELETE /bots/{id}  ──► MeetingBaas v2 API                  │
│  GET  /summaries                                            │
│  GET  /summaries/{bot_id}                                   │
│  GET  /transcript/live/{bot_id}                             │
│  POST /webhook      ◄── MeetingBaas callbacks               │
│                                                             │
│  WebSocket /ws/{client_id}      ◄── MeetingBaas audio       │
│  WebSocket /pipecat/{client_id} ◄── Pipecat subprocess      │
└─────────────────────────────────────────────────────────────┘
                              │
                    subprocess per bot
                              │
┌─────────────────────────────────────────────────────────────┐
│  Pipecat Pipeline  (scripts/meetingbaas.py)                 │
│                                                             │
│  WebsocketClientTransport                                   │
│    → WhisperSTTService   (local, faster-whisper)            │
│    → OLLamaLLMService    (local, Ollama)                    │
│    → KokoroTTSService    (local, kokoro-onnx)               │
│    → WebsocketClientTransport output                        │
│                                                             │
│  Background: writes summaries/<bot_id>.live.json every 5s  │
│  On exit:    writes summaries/<bot_id>.json (final)        │
└─────────────────────────────────────────────────────────────┘

Persistent files
  meeting_details.json          active bot registry
  summaries/<bot_id>.json       final transcript + structured summary
  summaries/<bot_id>.live.json  live transcript (deleted on meeting end)

Web UI layer (frontend/)
  React + Vite dev server (port 5173, proxies to 7014)
  OR  FastAPI serves frontend/dist/ at /ui (production)
```

---

## Feature #11 — Web UI (React + Vite + Tailwind + shadcn/ui)

### What was missing
Every action — sending a bot, watching transcripts, reading summaries — required opening Swagger UI, understanding the API schema, and crafting JSON payloads by hand. This was unusable for non-technical stakeholders.

### What was built

A fully client-side React application in `frontend/` with three pages:

| Page | Route | Purpose |
|------|-------|---------|
| Dashboard | `/` | Grid of all past/live meetings, sorted by recency. Badges show "Live" (yellow) or "Completed" (green). Auto-refreshes every 10 s. |
| New Meeting | `/new` | Form with URL validation, bot name, system prompt, and tools toggle. POSTs to `/bots`, then navigates to the meeting detail page. |
| Meeting Detail | `/meeting/:botId` | Polls `/transcript/live/{id}` every 5 s while the meeting is running, rendering a chat-bubble transcript. When the meeting ends (404 response) it automatically fetches `/summaries/{id}` and renders four structured cards: key points, action items, decisions, next steps, plus a collapsible full transcript. |

Additional components:

- **`ApiKeyGate`** — blocks the entire app until the MeetingBaas API key is entered. Key is persisted in `localStorage` and injected into every request via an Axios interceptor.
- **`Layout`** — top navigation bar with branding, Dashboard link, "New Meeting" CTA, and a sign-out button.
- **`TranscriptList`** — chat-bubble list that auto-scrolls during live meetings.

### Technical explanation

**Stack:** Vite + React 18 + TypeScript, Tailwind CSS v3, shadcn/ui primitives (Radix UI), TanStack Query v5 for data fetching + polling, React Router v6, Axios with a request interceptor.

**Dev workflow:** Vite proxies all `/bots`, `/summaries`, `/transcript` requests to the FastAPI server on port 7014, so no CORS changes were needed.

**Prod workflow:** `npm run build` outputs `frontend/dist/`. `app/main.py` mounts this directory at `/ui` via `StaticFiles(html=True)` when the folder exists. The `/ui` prefix is exempted from the API-key middleware (the JS bundle itself is public; all data requests still carry the key).

**Polling strategy:** TanStack Query's `refetchInterval` is used rather than WebSockets, keeping the implementation simple and reliable while staying within the 5-second live-transcript update cadence already established by the Pipecat background writer.

### Business value

- **Zero onboarding friction** — non-technical users can send a bot to a meeting, watch it in real time, and read the AI summary without any developer involvement.
- **Self-contained deployment** — after one `npm run build` the entire product (API + UI) is served from a single process and a single URL, with no additional hosting required.
- **Professional appearance** — polished card-based UI with live status badges, auto-scrolling transcript, and structured summary cards suitable for sharing with management or clients.
- **Extensibility** — the frontend is a standard Vite/React project; adding dark mode, authentication, or additional pages requires no backend changes.

---

## Bug Fixes — Post-UI Debugging Session

After the Web UI was built, end-to-end testing through Swagger UI revealed a
chain of silent failures. Each fix below was required before the next layer
could be diagnosed.

---

### Fix 1 — `logger.remove()` silencing the entire server

**Symptom:** Every call to `POST /bots` returned a generic HTTP 500 with no
traceback visible anywhere in the server logs.

**Root cause:** `config/image_uploader.py`'s `UTFSUploader.__init__` called
`logger.remove()` (Loguru) unconditionally at import time. Loguru's
`logger.remove()` with no argument removes **all** sinks globally — every
subsequent `logger.info()` / `logger.error()` call anywhere in the server
produced no output. The actual error was happening inside `image_service.py`
but was completely invisible.

**Fix:** Removed the `logger.remove()` and the replacement `logger.add()`
calls from `UTFSUploader.__init__`. The module now inherits the server's
already-configured logger.

**Impact:** All subsequent errors in this session became visible in the server
terminal, unlocking diagnosis of the real issues below.

---

### Fix 2 — `generate_persona_image` crashing on missing API key

**Symptom:** `POST /bots` returned 500. Once logging was restored (Fix 1) the
traceback pointed to `app/services/image_service.py`.

**Root cause:** `generate_persona_image()` unconditionally called the Replicate
API even when `REPLICATE_KEY` was not set in `.env`. The resulting
`ValueError` was re-raised instead of handled, propagating up through the
request handler.

**Fix:** Added an early `if not self.replicate_key: return None` guard. All
exceptions inside the function now log and return `None` gracefully rather
than re-raising. Image generation becomes optional: missing or failing image
generation no longer blocks bot creation.

---

### Fix 3 — `POST /bots` had no top-level error handler

**Symptom:** Any unhandled exception inside `join_meeting()` produced a raw
Django-style HTML traceback or a generic `{"detail":"Internal Server Error"}`
response — neither of which showed the actual error message in Swagger UI.

**Fix:** Wrapped the entire route logic in an inner `_join_meeting_impl()`
function. The outer `join_meeting()` catches all exceptions and returns a
structured JSON response:
```json
{"message": "Internal error: <exception text>", "status": "error"}
```
This made every subsequent error in this session immediately visible through
Swagger UI without needing to tail server logs.

---

### Fix 4 — `[WinError 206]` Windows path-length limit on subprocess launch

**Symptom:** After Fixes 1–3, `POST /bots` still returned 500 with the message:
```
Internal error: [WinError 206] The filename or extension is too long
```
The bot still joined the meeting because `create_meeting_bot()` completes
before `start_pipecat_process()` is called. The MeetingBaas API call succeeded;
the Pipecat subprocess failed to start.

**Root cause:** `core/process.py` passed the full `persona_data` dict as a
JSON string via `--persona-data-json` on the command line.  Windows'
`CreateProcess` API has a hard 32 767-character limit on total command-line
length. A large persona JSON string exceeded this limit.

**Fix:** `start_pipecat_process()` now writes `persona_data` to a
`tempfile.NamedTemporaryFile` (`.json`) and passes only the **file path** via
`--persona-data-file`. `scripts/meetingbaas.py` reads and immediately deletes
the file on startup.

---

### Fix 5 — `websockets.State` missing in websockets v13

**Symptom:** The Pipecat subprocess started but every audio frame produced:
```
Error processing frame: module 'websockets' has no attribute 'State'
```
The bot was present in the meeting but completely silent and non-responsive.

**Root cause:** `pipecat-ai`'s `WebsocketClientOutputTransport` references
`websockets.State` which existed in websockets ≤ 11. In websockets v12+ the
attribute was moved to `websockets.connection.State`. The project's
`poetry.lock` pinned `websockets` at v13.1.

**Fix:** Added a compatibility shim at the very top of
`scripts/meetingbaas.py`, before any pipecat imports:
```python
import websockets as _ws
if not hasattr(_ws, "State"):
    from websockets.connection import State as _WsState
    _ws.State = _WsState
```
Downgrading `websockets` was intentionally avoided to prevent breaking other
dependencies.

---

### Fix 6 — `bot_id` mismatch between API response and summary files

**Symptom:** `POST /bots` returned a `bot_id` (e.g.
`35850f25-a5a5-4647-8643-c4e1db346ad0`). Querying
`GET /transcript/live/{bot_id}` and `GET /summaries/{bot_id}` with that exact
ID both returned 404 "not found", even with the bot actively in the meeting.

**Root cause:** The Pipecat subprocess was using the **internal client UUID**
(generated by `uuid.uuid4()` in `app/routes.py`) as the key for all summary
file names — `summaries/<uuid>.live.json`, `summaries/<uuid>.json`. But
`POST /bots` returned the **MeetingBaas bot ID** (the UUID assigned by the
MeetingBaas API). These two IDs were different, so no file was ever found.

**Fix:**
- `core/process.py` passes `--meetingbaas-bot-id <id>` to the subprocess.
- `scripts/meetingbaas.py`'s `main()` accepts `meetingbaas_bot_id` and sets
  `bot_id = meetingbaas_bot_id` (falling back to the WebSocket-extracted ID
  only when the argument is absent). All file operations — `.live.json`,
  `.json`, `.speaker.json` — now use this unified ID.

---

### Fix 7 — Whisper STT failing on CPU-only machines (no CUDA)

**Symptom:** Even after Fix 6 unified the bot_id, the live transcript file was
never written. The summaries directory remained empty.

**Root cause:** `[Pipecat STDERR]` output (visible after Fix 1 restored
logging) showed:
```
Error processing frame: Library cublas64_12.dll is not found or cannot be loaded
```
`faster-whisper` defaulted to `device="auto"`, which selected CUDA/GPU.
The development machine has no CUDA installation, so every audio frame failed
to transcribe, producing zero conversation turns and therefore zero file writes.

**Fix:** Added `device="cpu"` and `compute_type="int8"` as constructor-level
arguments to `WhisperSTTService` (not inside `Settings`, which does not accept
those parameters):
```python
stt = WhisperSTTService(
    device="cpu",
    compute_type="int8",
    settings=WhisperSTTService.Settings(
        model=os.getenv("LOCAL_STT_MODEL", "base"),
        language=language,
    ),
)
```
`int8` quantisation gives efficient CPU inference with minimal accuracy loss.

**Result:** Live transcripts started appearing within 30 seconds of the bot
joining a meeting.

---

## Feature #12 — Real-Time Named Speaker Identification

### What was missing

The live transcript labelled every human turn as `"speaker": "Human"` and every
bot turn as `"speaker": "Bot"`. In a multi-participant meeting this makes
summaries ambiguous — it is impossible to tell who said what.

### What was built

A two-part, file-based speaker tracking system that operates across the
process boundary between the FastAPI server and the Pipecat subprocess:

**Part 1 — Speaker tracker in `app/websockets.py`**

MeetingBaas sends a text message on the `/ws/{client_id}` WebSocket every
~5 seconds with the full participant list and their current speaking status:
```json
[
  {"name": "BaaS onboarder", "id": 1, "isSpeaking": false},
  {"name": "Omnia Ayman",    "id": 2, "isSpeaking": true}
]
```
The WebSocket handler now parses these messages and, when any participant
(excluding the bot itself, identified by `persona_name`) has `isSpeaking:
true`, writes to `summaries/{meetingbaas_bot_id}.speaker.json`:
```json
{"current_speaker": "Omnia Ayman"}
```
This file is updated in real-time throughout the meeting.

**Part 2 — Turn labelling in `scripts/meetingbaas.py`**

The live transcript background task maintains a `speaker_map` dict
(`turn_index → name`). Every time a new "user" turn is detected in the LLM
context, the task immediately reads `.speaker.json` and permanently records the
current speaker for that turn index. This snapshot-on-detection approach ensures
that even if the speaker changes before the next 5-second poll, each turn
retains the name of the person who was speaking when it was first observed.

Bot turns use the persona's display name (e.g. `"BaaS onboarder"`) instead of
the generic `"Bot"`.

### Output shape

```json
{
  "bot_id": "cbf08efd-017a-4fe8-9bfc-f1de0825ff41",
  "transcript": [
    {"turn": 1, "speaker": "Omnia Ayman",    "content": "So today we will discuss..."},
    {"turn": 2, "speaker": "BaaS onboarder", "content": "Great, let me summarise..."},
    {"turn": 3, "speaker": "Omnia Ayman",    "content": "We have finished the bond details section..."}
  ]
}
```

### Technical detail

The speaker file acts as a lightweight IPC (inter-process communication)
channel between the server process and the Pipecat subprocess. A full IPC
mechanism (pipes, queues, shared memory) was intentionally avoided: a small
JSON file is simple, inspectable, and crash-safe.

The timing accuracy is inherently approximate: there is a window of up to
5 seconds between when someone starts speaking and when the transcript writer
snapshots the speaker file. In practice the gap is smaller because a new turn
only appears after Whisper finishes transcribing, which takes 2–4 seconds on
CPU — by which point the speaker file has already been updated several times.

### Business value

- **Meaningful summaries** — post-meeting structured summaries can now
  attribute each point, decision, and action item to the person who raised it.
- **Multi-participant support** — the system correctly identifies any number of
  human participants by their display names as registered with the meeting
  platform.
- **No additional infrastructure** — speaker identification is derived entirely
  from data MeetingBaas already sends; no separate diarisation service or GPU
  is required.

---

## Updated Architecture

```
┌─────────────────────────────────────────────────────────────┐
│  FastAPI Server  (api.py → app/main.py)                     │
│                                                             │
│  POST /bots         ──► MeetingBaas v2 API                  │
│  DELETE /bots/{id}  ──► MeetingBaas v2 API                  │
│  GET  /summaries                                            │
│  GET  /summaries/{bot_id}                                   │
│  GET  /transcript/live/{bot_id}                             │
│  POST /webhook      ◄── MeetingBaas callbacks               │
│                                                             │
│  WebSocket /ws/{client_id}      ◄── MeetingBaas audio +     │
│                                      isSpeaking updates     │
│  WebSocket /pipecat/{client_id} ◄── Pipecat subprocess      │
└─────────────────────────────────────────────────────────────┘
                              │
                    subprocess per bot
                              │
┌─────────────────────────────────────────────────────────────┐
│  Pipecat Pipeline  (scripts/meetingbaas.py)                 │
│                                                             │
│  WebsocketClientTransport                                   │
│    → WhisperSTTService   (CPU, int8, faster-whisper)        │
│    → OLLamaLLMService    (local, Ollama)                    │
│    → KokoroTTSService    (local, kokoro-onnx)               │
│    → WebsocketClientTransport output                        │
│                                                             │
│  Background: writes summaries/<bot_id>.live.json every 5s  │
│  On exit:    writes summaries/<bot_id>.json (final)        │
└─────────────────────────────────────────────────────────────┘

Persistent files
  meeting_details.json               active bot registry
  summaries/<bot_id>.json            final transcript + structured summary
  summaries/<bot_id>.live.json       live transcript (deleted on meeting end)
  summaries/<bot_id>.speaker.json    current human speaker (updated in real-time)

Web UI layer (frontend/)
  React + Vite dev server (port 5173, proxies to 7014)
  OR  FastAPI serves frontend/dist/ at /ui (production)
```
