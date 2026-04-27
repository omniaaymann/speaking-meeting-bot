# Full Technical Workflow

This document traces exactly what happens from the moment you click **Send Bot**
to the moment the meeting ends — every process, file, and API call involved.

---

## Overview

```
You (browser / Swagger)
    │
    │  POST /bots
    ▼
FastAPI Server  ──► MeetingBaas API  ──► Bot enters Google Meet
    │
    │  spawns subprocess
    ▼
Pipecat Pipeline  ◄──► /pipecat/{client_id} WebSocket
    │                                            ▲
    │                           MeetingBaas streams audio here
    │                               /ws/{client_id} WebSocket
    ▼
Whisper STT → Ollama LLM → Kokoro TTS
    │
    ├── every 5 s → summaries/{bot_id}.live.json
    └── on exit  → summaries/{bot_id}.json
```

---

## Phase 1 — Bot Creation (`POST /bots`)

### Step 1: Persona resolution

When you call `POST /bots` the server first decides **which persona the bot will
use**. There are two paths:

| You provide | What happens |
|---|---|
| A custom `prompt` | Ollama analyses the prompt to extract a `name`, `gender`, `description`, and `characteristics`. This becomes a temporary on-the-fly persona. |
| A `personas` list or `bot_name` | The server looks up a pre-defined persona folder under `config/personas/<name>/`. |
| Nothing | A random pre-defined persona is selected. |

The resolved persona contains:
- `name` — display name shown in the meeting
- `prompt` — the system instructions that shape the bot's behaviour
- `gender` — used to pick a Kokoro TTS voice (male → `am_michael`, female → `af_heart`)
- `image` — avatar URL shown next to the bot in the meeting

### Step 2: Image generation (optional)

If the persona has no image URL, the server calls **Replicate** to generate a
portrait via Stable Diffusion. If `REPLICATE_KEY` is not set, this step is
silently skipped.

### Step 3: Voice matching (optional)

If the persona has no Cartesia voice ID, `VoiceUtils.match_voice_to_persona()`
picks an appropriate voice based on the persona's characteristics.

### Step 4: Two IDs are created

| ID | Who creates it | What it's used for |
|---|---|---|
| `bot_client_id` | Our server (`uuid.uuid4()`) | Internal: WebSocket path `/ws/{bot_client_id}`, Pipecat WebSocket `/pipecat/{bot_client_id}`, `MEETING_DETAILS` key |
| `meetingbaas_bot_id` | MeetingBaas API | Returned to you in the response; used as the key for all summary files |

### Step 5: MeetingBaas API call

The server calls **`POST https://api.meetingbaas.com/v2/bots`** with:
- `meeting_url` — Google Meet / Zoom / Teams link
- `streaming_config.input_url` — the **public** ngrok WebSocket URL
  (`wss://<ngrok-id>.ngrok-free.app/ws/{bot_client_id}`)
- `streaming_config.output_url` — same host, same path (MeetingBaas both
  sends and receives on the same connection)
- `bot_name`, `bot_image`, `entry_message`, `deduplication_key`

MeetingBaas deploys a headless Chrome browser, navigates to the meeting URL,
and returns a `bot_id` (this becomes your `meetingbaas_bot_id`).

### Step 6: Pipecat subprocess is launched

The server writes `persona_data` to a temporary JSON file
(`tempfile.NamedTemporaryFile`) and starts `scripts/meetingbaas.py` as a
separate OS process via `subprocess.Popen`. The command looks like:

```
python scripts/meetingbaas.py
  --client-id          <bot_client_id>
  --websocket-url      ws://localhost:7014/pipecat/<bot_client_id>
  --meeting-url        <meeting_url>
  --persona-data-file  C:\Temp\<random>.json
  --meetingbaas-bot-id <meetingbaas_bot_id>
  --streaming-audio-frequency 16khz
  [--enable-tools]
```

> **Why a temp file for persona data?**  
> Windows' `CreateProcess` API limits the total command line to 32 767 chars.
> Large persona JSON strings exceed this. Passing a file path sidesteps the limit.

The server immediately responds to you with:
```json
{"bot_id": "<meetingbaas_bot_id>"}
```
**Save this ID** — it is the key you use for all subsequent API calls.

---

## Phase 2 — Pipecat Pipeline Startup

The `scripts/meetingbaas.py` subprocess runs concurrently with the server. It
does the following on startup:

1. Applies the websockets v13 compatibility shim (`websockets.State`).
2. Reads and deletes the temp persona JSON file.
3. Sets `bot_id = meetingbaas_bot_id` so all files are keyed by the ID you
   received from `POST /bots`.
4. Initialises the three AI services:
   - **WhisperSTTService** — `faster-whisper`, model `base` (configurable via
     `LOCAL_STT_MODEL` env var), forced `device="cpu"` + `compute_type="int8"`
     for machines without CUDA.
   - **OLLamaLLMService** — connects to the local Ollama server
     (`http://localhost:11434`) using the model specified in `OLLAMA_MODEL`
     (default `llama3.1:8b`).
   - **KokoroTTSService** — uses the local `kokoro-onnx` model
     (`~/.cache/kokoro-onnx/kokoro-v1.0.onnx`).
5. Builds the Pipecat pipeline:
   ```
   WebsocketClientInputTransport
     → WhisperSTTService
     → LLMUserAggregator (VAD-aware)
     → OLLamaLLMService
     → KokoroTTSService
     → LLMAssistantAggregator
     → WebsocketClientOutputTransport
   ```
6. The `WebsocketClientTransport` connects to **our own server** at
   `ws://localhost:7014/pipecat/{bot_client_id}`. This is the internal loopback;
   it does **not** connect directly to MeetingBaas.
7. If an `entry_message` is configured, the pipeline queues it 2 seconds after
   start so the bot speaks a greeting.
8. Starts the **live transcript background task** (`asyncio.create_task`).

---

## Phase 3 — During the Meeting (Audio Loop)

Once the bot is in the meeting, three things happen continuously and
concurrently:

### 3a. Audio forwarding (server ↔ MeetingBaas ↔ Pipecat)

```
MeetingBaas
  │  binary audio frames (PCM 16 kHz)
  │  text frames (participant status JSON)
  ▼
/ws/{bot_client_id}  ←── app/websockets.py
  │
  ├── binary → MessageRouter.send_to_pipecat()
  │             converts raw PCM → Protobuf frame
  │             sends to /pipecat/{bot_client_id}
  │
  └── text  → speaker tracker (see §3b)

/pipecat/{bot_client_id}
  │  Protobuf audio frames
  ▼
Pipecat subprocess (WebsocketClientInputTransport)
  → Whisper STT → LLM → Kokoro TTS
  → WebsocketClientOutputTransport
  │  Protobuf audio frames (bot speech)
  ▼
/pipecat/{bot_client_id} → MessageRouter.send_from_pipecat()
  converts Protobuf → raw PCM
  sends binary back to MeetingBaas → participant hears the bot speak
```

### 3b. Speaker identification (real-time)

MeetingBaas sends a **text message** on `/ws/{bot_client_id}` roughly every
5 seconds with the full participant list and their speaking status:

```json
[
  {"name": "BaaS onboarder", "id": 1, "timestamp": 1776851066016, "isSpeaking": false},
  {"name": "Omnia Ayman",    "id": 2, "timestamp": 1776851066016, "isSpeaking": true}
]
```

The WebSocket handler (`app/websockets.py`) parses every text message:
1. Looks for any participant with `isSpeaking: true`.
2. Skips the bot itself by comparing `participant.name` against `persona_name`.
3. Writes the speaker's name to `summaries/{meetingbaas_bot_id}.speaker.json`:
   ```json
   {"current_speaker": "Omnia Ayman"}
   ```

This file is updated in real-time throughout the meeting.

> **Why a file instead of a shared variable?**  
> The speaker tracker runs in the main server process; the Pipecat pipeline
> runs in a separate OS subprocess. They do not share memory. A small JSON file
> is the simplest, crash-safe IPC mechanism available without adding a message
> queue or socket.

### 3c. Live transcript writer (Pipecat subprocess)

Every 5 seconds the background task in `scripts/meetingbaas.py`:
1. Reads `context.messages` — the LLM's running message list.
2. Filters to `role == "user"` (transcribed human speech) and
   `role == "assistant"` (bot responses).
3. If the count has changed since the last check:
   - For each **new user turn**, reads `.speaker.json` and permanently stores
     `speaker_map[turn_index] = "Omnia Ayman"` (or falls back to `"Human"` if
     the file doesn't exist yet).
   - Writes `summaries/{bot_id}.live.json`:
     ```json
     {
       "bot_id": "...",
       "updated_at": "2026-04-22T10:00:04Z",
       "turn_count": 4,
       "transcript": [
         {"turn": 1, "speaker": "Omnia Ayman",    "content": "So today we will discuss..."},
         {"turn": 2, "speaker": "BaaS onboarder", "content": "Great, I'll summarise that."}
       ]
     }
     ```

You can poll `GET /transcript/live/{bot_id}` at any time to see the current
state of the conversation.

---

## Phase 4 — Meeting End

### What triggers the end?

There are **two ways** the meeting can end:

| Trigger | Who initiates | What happens |
|---|---|---|
| **You click "End Meeting" / "Leave"** in Google Meet | Participant (you or someone else) | Google Meet closes. MeetingBaas detects the bot was kicked and sends a `bot.completed` webhook. The Pipecat pipeline's WebSocket to MeetingBaas closes, the pipeline runner exits naturally. |
| **`DELETE /bots/{bot_id}`** | You (via Swagger / UI) | Server calls MeetingBaas API to forcibly eject the bot, closes WebSocket connections, and terminates the Pipecat subprocess. |

### Do you need to call `DELETE /bots/{bot_id}`?

**Short answer: no — but it is good practice to do so.**

- If the meeting ends naturally (everyone leaves / host ends it), MeetingBaas
  ejects the bot automatically, the Pipecat pipeline exits on its own, and the
  final summary is saved.
- However, `MEETING_DETAILS` and the Pipecat process entry stay in memory
  until the server is restarted or `DELETE /bots/{bot_id}` is called. Calling
  it explicitly ensures the server is cleanly tidied up and releases any
  ngrok URL reservation for that bot.

### What happens when the pipeline exits (either way)?

The `finally` block in `scripts/meetingbaas.py` runs:

1. **Cancels the live transcript writer task.**
2. Reads `context.messages` one final time.
3. If there are any `user` or `assistant` messages, calls
   `save_conversation_and_summarize(bot_id, conversation)`:
   - Writes the full conversation + structured summary to
     `summaries/{bot_id}.json`.
   - Calls Ollama to generate a JSON-structured summary with:
     `overview`, `key_points`, `action_items`, `decisions`, `next_steps`.
   - Deletes `summaries/{bot_id}.live.json` (the live file is replaced by the
     final file).

### What happens in the webhook?

Separately, MeetingBaas sends a `POST /webhook` callback with
`event = "bot.completed"`. This payload includes MeetingBaas's own
server-side diarized transcript (with real speaker names based on their
diarisation engine) and the recording URL.

The server merges this into the summary file:
- Stores `named_transcript` (MeetingBaas's speaker-attributed turns).
- Regenerates the structured summary using named turns if available.
- Stores `recording_url` and `transcript_url` at the top level.

After this, `GET /summaries/{bot_id}` returns the complete record.

---

## File Map

| File | Created by | Purpose | Deleted when |
|---|---|---|---|
| `meeting_details.json` | Server on every `POST /bots` | Persists `MEETING_DETAILS` across server restarts | `DELETE /bots/{id}` |
| `summaries/{bot_id}.speaker.json` | Server WebSocket handler | Current human speaker (updated every ~5 s) | Not deleted automatically |
| `summaries/{bot_id}.live.json` | Pipecat subprocess (every 5 s) | Live transcript for in-progress meeting | When Pipecat `finally` runs (meeting ends) |
| `summaries/{bot_id}.json` | Pipecat subprocess `finally` block | Final transcript + AI structured summary | Never (permanent record) |

---

## Speaker Identification — How It Actually Works

This is the question most people ask first.

**MeetingBaas does not give us a per-speaker audio stream.** The audio we
receive on `/ws/{client_id}` is a **single mixed PCM stream** of all
participants. Whisper transcribes it as one voice.

Speaker names come from **two sources** depending on the moment:

### During the meeting (live transcript)

MeetingBaas sends a participant list JSON every ~5 seconds with `isSpeaking`
flags. We track whichever non-bot participant currently has `isSpeaking: true`
and snapshot that name at the exact moment a new transcript turn is detected.

This is approximate but accurate in practice because:
1. The `isSpeaking` update arrives before the audio segment ends.
2. Whisper's transcription has a 2–4 second CPU latency, during which the
   speaker file has already been updated.
3. The name is snapshotted once per turn and never overwritten.

**Limitation:** If two people speak at almost the same time, only one name
will be captured (whoever triggered `isSpeaking: true` last).

### After the meeting (final summary)

MeetingBaas sends a `bot.completed` webhook with a **proper diarized
transcript** produced by their server-side speaker diarisation engine. This
gives a more accurate speaker-attributed transcript, which we use to
regenerate the structured summary.

So the final `GET /summaries/{bot_id}` response uses MeetingBaas's diarisation
(accurate), while the live `GET /transcript/live/{bot_id}` uses the real-time
`isSpeaking` tracking (approximate but immediate).

---

## End-to-End Timeline

```
t=0s    POST /bots called
t=1s    MeetingBaas API returns bot_id; Pipecat subprocess starts
t=5s    Bot appears in meeting (headless Chrome loaded)
t=8s    Pipecat models loaded (Whisper base, Ollama, Kokoro)
t=10s   Bot speaks entry message ("Hello, I'm here to assist...")
t=15s   First participant speaks
t=17s   Whisper transcribes speech (CPU ~2s latency)
t=17s   LLM generates response (~1–3s depending on length)
t=20s   Bot speaks response via Kokoro TTS
t=25s   Live transcript updated (next 5s poll cycle)
        GET /transcript/live/{bot_id} → shows first two turns with speaker names

...meeting continues...

t=Xm    Host ends meeting in Google Meet
t=Xm+2s Pipecat pipeline exits; final summary saved to summaries/{bot_id}.json
t=Xm+30s MeetingBaas sends bot.completed webhook with diarized transcript
t=Xm+31s Summary re-generated with accurate speaker names
        GET /summaries/{bot_id} → full record available
```
