# Local AI Migration — Summary & Getting Started

This project runs an AI meeting bot using **100% local AI** (no paid cloud APIs needed for the core bot):

| Layer | Before (cloud) | Now (local) |
|-------|---------------|-------------|
| LLM | OpenAI GPT-4 | Ollama (`llama3.1:8b`) |
| STT | Deepgram | faster-whisper (`base` model) |
| TTS | Cartesia | Kokoro ONNX |
| Meeting join | MeetingBaas | MeetingBaas (still required) |

---

## Prerequisites

- **Docker Desktop** running (for Ollama)
- **Python 3.11–3.13** installed
- A **MeetingBaas API key** — get one at [meetingbaas.com](https://meetingbaas.com)

---

## Step-by-step: First run

### 1. Start Ollama

```powershell
docker run -d -p 11434:11434 --name ollama ollama/ollama
docker exec ollama ollama pull llama3.1:8b
```

> First pull is ~5 GB. For a faster test use `llama3.2:1b` instead.

### 2. Set up your `.env`

Copy `.env.example` to `.env` and fill in at minimum:

```env
MEETING_BAAS_API_KEY=<your key from meetingbaas.com>
OLLAMA_BASE_URL=http://localhost:11434/v1
LOCAL_LLM_MODEL=llama3.1:8b
LOCAL_STT_MODEL=base
```

Everything else is optional for a basic test.

### 3. Install dependencies (first time only)

```powershell
python -m poetry install
```

### 4. Start the API server

```powershell
python -m poetry run python -m uvicorn api:app --port 7014
```

Server starts at **http://localhost:7014** — check `/docs` for the interactive Swagger UI.

### 5. Send a bot to a meeting

POST to `/bots` with your meeting URL and persona. The bot will join, listen, and speak using local AI. See `/docs` for the full request schema.

---

## What happens on first bot launch

- **Kokoro** (TTS) downloads its ONNX voice model (~few hundred MB) on first use
- **faster-whisper** (STT) downloads the `base` model (~150 MB) on first use
- Both are cached locally — subsequent launches are instant

---

## Key files changed in this migration

| File | What changed |
|------|-------------|
| `pyproject.toml` | Swapped extras: added `kokoro`, `whisper`; removed `cartesia`, `deepgram`, `daily` |
| `scripts/meetingbaas.py` | LLM→Ollama, STT→Whisper, TTS→Kokoro |
| `app/services/persona_detail_extraction.py` | JSON extraction via Ollama instead of OpenAI |
| `config/voice_utils.py` | Deterministic Kokoro voice from persona gender |
| `.env.example` | Added `OLLAMA_BASE_URL`, `LOCAL_LLM_MODEL`, `LOCAL_STT_MODEL` |

---

## Optional extras

| Feature | What you need |
|---------|--------------|
| Multiple bots | `NGROK_AUTHTOKEN` in `.env` |
| Persona image generation | `REPLICATE_KEY` or `STABILITY_AI_API_KEY` |
| Image hosting | `UTFS_KEY` + `APP_ID` |

---

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `'poetry' is not recognized` | Run as `python -m poetry …` instead |
| `[WinError 10048]` port in use | Kill old process: `Stop-Process -Id (Get-NetTCPConnection -LocalPort 7014).OwningProcess -Force` |
| Ollama model not found | Run `docker exec ollama ollama pull llama3.1:8b` |
| Whisper/Kokoro slow first run | Normal — models download once, then cache |
