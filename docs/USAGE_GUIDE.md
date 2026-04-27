# Usage Guide

This guide walks you through starting the server, opening Swagger, and using every API endpoint. Commands are provided for both **Windows** and **Mac/Linux**.

---

## Prerequisites

| Requirement | Notes |
|---|---|
| Python 3.11+ | Windows: Microsoft Store or python.org installer |
| Poetry | Dependency manager — `pip install poetry` |
| Ollama | Local LLM — download from [ollama.com](https://ollama.com) |
| ngrok account | Free tier at [ngrok.com](https://ngrok.com) — needed for public WebSocket URL |

---

## 1. Environment setup

Copy the example file and fill in your values:

**Windows (CMD)**
```cmd
copy .env.example .env
notepad .env
```

**Mac/Linux**
```bash
cp .env.example .env
nano .env  # or open in any editor
```

Minimum required values in `.env`:

```env
MEETING_BAAS_API_KEY=mb-xxxxxxxxxxxx
OLLAMA_BASE_URL=http://localhost:11434/v1
LOCAL_LLM_MODEL=llama3.1:8b
LOCAL_STT_MODEL=base
NGROK_AUTHTOKEN=your_token_here
BASE_URL=https://your-ngrok-url.ngrok-free.app
```

> `BASE_URL` is set after you start the ngrok tunnel in step 3.

---

## 2. Install dependencies

**Windows**
```cmd
python -m poetry install
```

**Mac/Linux**
```bash
poetry install
```

---

## 3. Start Ollama

Make sure Ollama is running and the model is pulled:

**Windows / Mac (same commands)**
```bash
ollama serve
```
In a second terminal:
```bash
ollama pull llama3.1:8b
```

Verify Ollama is up: open `http://localhost:11434` in a browser — you should see `"Ollama is running"`.

---

## 4. Start the ngrok tunnel

The tunnel exposes your local port 7014 to a public HTTPS/WSS URL that MeetingBaas can reach.

**Windows**
```cmd
python -m poetry run python scripts/start_tunnel.py
```

**Mac/Linux**
```bash
poetry run python scripts/start_tunnel.py
```

The script prints a URL like `https://abc123.ngrok-free.app`. Copy it and set `BASE_URL` in `.env`:

```env
BASE_URL=https://abc123.ngrok-free.app
```

Keep this terminal open. If the tunnel stops, MeetingBaas can no longer reach your server.

---

## 5. Start the API server

Open a **new terminal** in the project root.

**Windows**
```cmd
python -m poetry run python -m uvicorn api:app --port 7014
```

**Mac/Linux**
```bash
poetry run api
```

Expected output:
```
INFO:     Application startup complete.
INFO:     Uvicorn running on http://127.0.0.1:7014
```

### Killing a stale process on port 7014

**Windows**
```cmd
netstat -ano | findstr :7014
taskkill /PID <pid_from_above> /F
```

**Mac/Linux**
```bash
lsof -ti :7014 | xargs kill -9
```

---

## 6. Open Swagger UI

Navigate to:

```
http://localhost:7014/docs
```

### Setting the API key in Swagger

All protected endpoints require the header `x-meeting-baas-api-key`.

1. Click the **Authorize** button (lock icon, top right of the Swagger page)
2. Enter your MeetingBaas API key in the `x-meeting-baas-api-key` field
3. Click **Authorize**, then **Close**

Every request made from Swagger will now include your key automatically.

---

## 7. Endpoints

### `POST /bots` — Send a bot into a meeting

Deploys a speaking AI bot into a Google Meet, Zoom, or Teams meeting.

**Swagger:** expand `POST /bots` → click **Try it out** → fill in the body → **Execute**.

**Windows (curl equivalent — use PowerShell)**
```powershell
Invoke-RestMethod -Method POST -Uri "http://localhost:7014/bots" `
  -Headers @{"x-meeting-baas-api-key"="mb-xxxx"; "Content-Type"="application/json"} `
  -Body '{"meeting_url":"https://meet.google.com/abc-defg-hij","persona_name":"Meeting Assistant","prompt":"You are a helpful meeting assistant. Greet everyone and offer to take notes."}'
```

**Mac/Linux**
```bash
curl -X POST http://localhost:7014/bots \
  -H "x-meeting-baas-api-key: mb-xxxx" \
  -H "Content-Type: application/json" \
  -d '{"meeting_url":"https://meet.google.com/abc-defg-hij","persona_name":"Meeting Assistant","prompt":"You are a helpful meeting assistant."}'
```

**Response** (201 Created):
```json
{ "bot_id": "fed36a1a-1b67-47e2-ba7f-bf13154987ea" }
```

Save the `bot_id` — you need it to remove the bot or retrieve its summary.

**Key request fields:**

| Field | Required | Description |
|---|---|---|
| `meeting_url` | Yes | Full Google Meet / Zoom / Teams URL |
| `persona_name` | No | Display name shown in the meeting (default: `"Meeting Assistant"`) |
| `prompt` | No | Free-text instruction that shapes the bot's personality and role |
| `enable_tools` | No | `true` to enable weather/time function tools (default: `false`) |

---

### `DELETE /bots/{bot_id}` — Remove a bot from a meeting

**Windows**
```powershell
Invoke-RestMethod -Method DELETE -Uri "http://localhost:7014/bots/fed36a1a-1b67-47e2-ba7f-bf13154987ea" `
  -Headers @{"x-meeting-baas-api-key"="mb-xxxx"; "Content-Type"="application/json"} `
  -Body '{"bot_id":"fed36a1a-1b67-47e2-ba7f-bf13154987ea"}'
```

**Mac/Linux**
```bash
curl -X DELETE http://localhost:7014/bots/fed36a1a-1b67-47e2-ba7f-bf13154987ea \
  -H "x-meeting-baas-api-key: mb-xxxx" \
  -H "Content-Type: application/json" \
  -d '{"bot_id":"fed36a1a-1b67-47e2-ba7f-bf13154987ea"}'
```

---

### `GET /summaries` — List all meeting summaries

Returns metadata for every completed meeting, newest first.

**Windows**
```powershell
Invoke-RestMethod -Uri "http://localhost:7014/summaries" `
  -Headers @{"x-meeting-baas-api-key"="mb-xxxx"}
```

**Mac/Linux**
```bash
curl http://localhost:7014/summaries \
  -H "x-meeting-baas-api-key: mb-xxxx"
```

**Response:**
```json
{
  "summaries": [
    {
      "bot_id": "26a8b284-...",
      "meeting_url": "https://meet.google.com/...",
      "bot_name": "Meeting Assistant",
      "ended_at": "2026-04-15T10:30:00Z",
      "has_summary": true,
      "message_count": 12
    }
  ]
}
```

---

### `GET /summaries/{bot_id}` — Full transcript + structured summary

Returns the complete post-meeting data for a specific bot, including the structured summary and numbered transcript.

**Windows**
```powershell
Invoke-RestMethod -Uri "http://localhost:7014/summaries/26a8b284-2005-4fc0-977c-25ee1d889b1f" `
  -Headers @{"x-meeting-baas-api-key"="mb-xxxx"}
```

**Mac/Linux**
```bash
curl http://localhost:7014/summaries/26a8b284-2005-4fc0-977c-25ee1d889b1f \
  -H "x-meeting-baas-api-key: mb-xxxx"
```

**Response shape:**
```json
{
  "bot_id": "26a8b284-...",
  "meeting_url": "https://meet.google.com/...",
  "bot_name": "Meeting Assistant",
  "ended_at": "2026-04-15T10:30:00Z",
  "transcript": [
    { "turn": 1, "speaker": "Human", "content": "Can you summarise what we covered?" },
    { "turn": 2, "speaker": "Bot", "content": "Sure! We discussed..." }
  ],
  "structured_summary": {
    "overview": "The meeting covered project timelines and budget approval.",
    "key_points": ["Q3 deadline confirmed", "Budget approved at $50k"],
    "action_items": ["Alice to send updated spec by Friday"],
    "decisions": ["Use vendor A for infrastructure"],
    "next_steps": ["Schedule follow-up in two weeks"]
  },
  "raw_summary": "The meeting covered...",
  "conversation": [...]
}
```

---

### `GET /transcript/live/{bot_id}` — Live transcript during a meeting

Returns the transcript of an **in-progress** meeting, updated after each bot response turn. The `bot_id` here is the internal client UUID returned by `POST /bots` ... no, it's the MeetingBaas `bot_id` from the 201 response.

**Windows**
```powershell
Invoke-RestMethod -Uri "http://localhost:7014/transcript/live/fed36a1a-1b67-47e2-ba7f-bf13154987ea" `
  -Headers @{"x-meeting-baas-api-key"="mb-xxxx"}
```

**Mac/Linux**
```bash
curl http://localhost:7014/transcript/live/fed36a1a-1b67-47e2-ba7f-bf13154987ea \
  -H "x-meeting-baas-api-key: mb-xxxx"
```

Returns 404 if the meeting has not started. Returns 200 with transcript turns once the bot is active. Updated roughly every 5 seconds (after each conversation exchange).

---

### `GET /health` — Health check (no auth required)

```
http://localhost:7014/health
```

Returns service name, version, and a list of main endpoints.

---

### `POST /webhook` — MeetingBaas event callback (internal)

This endpoint is called automatically by MeetingBaas when bot events occur (`bot.joined`, `bot.left`, `bot.completed`). You do not call this manually. The `BASE_URL` in `.env` must be set correctly so MeetingBaas can reach it.

---

## 8. Using the Web UI

Instead of Swagger, you can use the built-in React web interface — no technical knowledge required.

### Development mode (recommended while building / testing)

Open **two terminals**:

**Terminal 1 — API server**
```powershell
# Windows
python -m poetry run python -m uvicorn api:app --port 7014 --reload
```
```bash
# Mac / Linux
poetry run uvicorn api:app --port 7014 --reload
```

**Terminal 2 — Vite dev server**
```powershell
cd frontend
npm install        # first time only
npm run dev
```

Then open **http://localhost:5173** in your browser.  
The Vite dev server automatically proxies all `/bots`, `/summaries`, `/transcript` etc. calls to the API on port 7014, so there is no CORS issue.

### Production mode (single URL, no separate dev server)

Build the frontend once:
```powershell
cd frontend
npm run build
```

The compiled files land in `frontend/dist/`. The FastAPI server automatically detects them and serves the UI at **http://localhost:7014/ui**.

You only need to rebuild after making code changes to the frontend.

### UI walkthrough

| Step | What to do |
|------|-----------|
| 1 | Open the URL and enter your **MeetingBaas API key** — it is stored only in your browser's local storage. |
| 2 | The **Dashboard** shows all past and in-progress meetings. Click **Send New Bot** to start. |
| 3 | Fill in the **meeting URL** (Google Meet, Zoom, Teams, etc.), optionally a bot name and system prompt, then click **Send Bot to Meeting**. |
| 4 | You are redirected to the **Meeting Detail** page, which shows a live scrolling transcript updated every 5 seconds while the meeting is running. |
| 5 | When the meeting ends, the page automatically switches to the **structured summary**: overview, key points, action items, decisions, and next steps. |
| 6 | Click **Remove Bot** on any page to stop the bot and delete it from the list. |

---

## 9. Troubleshooting

### `'poetry' is not recognized`
On Windows, use `python -m poetry run ...` instead of `poetry run ...`.

### `Port 7014 already in use`
```cmd
netstat -ano | findstr :7014
taskkill /PID <pid> /F
```

### Bot joins but does not speak
The Kokoro TTS model may be corrupted or missing. Delete and re-download:
```
C:\Users\<you>\.cache\kokoro-onnx\kokoro-v1.0.onnx
```
Then restart the server — the model re-downloads automatically on the next bot request.

### `No meeting details found for client ...`
The server was restarted after a bot was created but before the bot connected. Bot state is now persisted to `meeting_details.json` — this error should only occur for bots created on a previous server version. Create a new bot.

### Bot connects but audio is not routed
Check that the ngrok tunnel is still running and that `BASE_URL` in `.env` matches the current tunnel URL (ngrok free-tier URLs change on each restart).

### Ollama not responding
Verify Ollama is running: `ollama list`. If no models appear, run `ollama pull llama3.1:8b`.

### `InvalidProtobuf: Load model from kokoro-v1.0.onnx failed`
Partial download of the Kokoro ONNX model. Delete `~/.cache/kokoro-onnx/kokoro-v1.0.onnx` and restart the server.
