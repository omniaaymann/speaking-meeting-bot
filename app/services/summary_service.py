"""
Meeting summary service.

Saves conversation transcripts and generates AI summaries via Ollama
when a meeting ends. Files are written to the summaries/ directory.

File layout:
  summaries/<bot_id>.json      — final transcript + structured summary
  summaries/<bot_id>.live.json — live transcript updated during the meeting
"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

SUMMARIES_DIR = Path("summaries")
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1")
LOCAL_LLM_MODEL = os.getenv("LOCAL_LLM_MODEL", "llama3.1:8b")


def _summaries_dir() -> Path:
    SUMMARIES_DIR.mkdir(exist_ok=True)
    return SUMMARIES_DIR


def summary_path(bot_id: str) -> Path:
    return _summaries_dir() / f"{bot_id}.json"


def live_transcript_path(bot_id: str) -> Path:
    return _summaries_dir() / f"{bot_id}.live.json"


def load_summary(bot_id: str) -> Optional[Dict]:
    path = summary_path(bot_id)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return None


def load_live_transcript(bot_id: str) -> Optional[Dict]:
    path = live_transcript_path(bot_id)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return None


def save_summary(bot_id: str, data: Dict) -> Path:
    path = summary_path(bot_id)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def write_live_transcript(bot_id: str, context_messages: List[Dict]) -> None:
    """
    Write the current conversation context to a .live.json file so that
    GET /transcript/live/{bot_id} can serve it while the meeting is running.
    Called from meetingbaas.py after each LLM turn.
    """
    turns = [
        m for m in context_messages
        if m.get("role") in ("user", "assistant") and m.get("content", "").strip()
    ]
    live_data = {
        "bot_id": bot_id,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "turn_count": len(turns),
        "transcript": [
            {
                "turn": i + 1,
                "speaker": "Human" if m["role"] == "user" else "Bot",
                "content": m["content"].strip(),
            }
            for i, m in enumerate(turns)
        ],
    }
    _summaries_dir()
    live_transcript_path(bot_id).write_text(
        json.dumps(live_data, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def list_summaries() -> List[Dict]:
    """Return metadata for all saved summaries, newest first."""
    results = []
    for f in sorted(
        _summaries_dir().glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True
    ):
        if f.name.endswith(".live.json"):
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            results.append({
                "bot_id": data.get("bot_id", f.stem),
                "meeting_url": data.get("meeting_url", ""),
                "bot_name": data.get("bot_name", ""),
                "started_at": data.get("started_at", ""),
                "ended_at": data.get("ended_at", ""),
                "has_summary": bool(data.get("structured_summary") or data.get("raw_summary")),
                "has_named_speakers": bool(data.get("named_transcript")),
                "message_count": len(data.get("conversation", [])),
                "structured_summary": data.get("structured_summary"),
            })
        except Exception:
            pass
    return results


def _call_ollama(prompt: str, expect_json: bool = False) -> str:
    """Send a single prompt to Ollama and return the response text."""
    try:
        url = f"{OLLAMA_BASE_URL.rstrip('/v1').rstrip('/')}/api/generate"
        payload: Dict[str, Any] = {
            "model": LOCAL_LLM_MODEL,
            "prompt": prompt,
            "stream": False,
        }
        if expect_json:
            payload["format"] = "json"
        resp = requests.post(url, json=payload, timeout=120)
        resp.raise_for_status()
        return resp.json().get("response", "").strip()
    except Exception as e:
        return f"[Summary generation failed: {e}]"


def _build_transcript_text(conversation: List[Dict]) -> tuple[List[Dict], str]:
    """
    Returns (turns, transcript_text) where turns is the filtered list and
    transcript_text is the human-readable version for prompting.
    """
    turns = [
        m for m in conversation
        if m.get("role") in ("user", "assistant") and m.get("content", "").strip()
    ]
    lines = []
    for m in turns:
        speaker = "Human" if m["role"] == "user" else "Bot"
        lines.append(f"{speaker}: {m['content'].strip()}")
    return turns, "\n".join(lines)


def _parse_named_transcript(raw_transcript: List[Dict]) -> tuple[List[Dict], str]:
    """
    Convert the MeetingBaas bot.completed transcript payload into a list of
    named turns and a plain-text version suitable for prompting.

    MeetingBaas format:
        [ { "speaker": "Alice", "words": [ {"word": "hi", "start": 0.0, ...} ] }, ... ]

    Returns:
        (turns, text) where turns is a list of {speaker, content} dicts and
        text is the newline-joined readable version.
    """
    turns: List[Dict] = []
    for entry in raw_transcript:
        speaker = entry.get("speaker") or "Unknown"
        words = entry.get("words", [])
        sentence = " ".join(w.get("word", "") for w in words if w.get("word")).strip()
        if not sentence:
            continue
        # Merge consecutive turns from the same speaker
        if turns and turns[-1]["speaker"] == speaker:
            turns[-1]["content"] += " " + sentence
        else:
            turns.append({"speaker": speaker, "content": sentence})

    text = "\n".join(f'{t["speaker"]}: {t["content"]}' for t in turns)
    return turns, text


def generate_structured_summary(
    conversation: List[Dict],
    named_transcript: Optional[List[Dict]] = None,
) -> Dict:
    """
    Ask Ollama to produce a structured JSON summary of the conversation.
    Returns a dict with keys: overview, key_points, action_items, decisions, next_steps.

    If named_transcript (from MeetingBaas bot.completed webhook) is provided it is
    preferred over the generic Human/Bot conversation because it carries real speaker names.
    Falls back gracefully if Ollama does not return valid JSON.
    """
    empty = {
        "overview": "No conversation recorded.",
        "key_points": [],
        "action_items": [],
        "decisions": [],
        "next_steps": [],
    }

    if named_transcript:
        turns, transcript_text = _parse_named_transcript(named_transcript)
    else:
        turns, transcript_text = _build_transcript_text(conversation)

    if not turns:
        return empty

    prompt = (
        "You are a professional meeting analyst. Below is the transcript of a meeting "
        "with the real names of each participant.\n\n"
        f"{transcript_text}\n\n"
        "Analyse the transcript and return a JSON object with exactly these keys:\n"
        '  "overview"     — a single paragraph summarising the whole meeting\n'
        '  "key_points"   — a JSON array of the most important points discussed\n'
        '  "action_items" — a JSON array of tasks or follow-ups, attributed by name where possible\n'
        '  "decisions"    — a JSON array of decisions that were made\n'
        '  "next_steps"   — a JSON array of agreed next steps or plans\n\n'
        "Return only the JSON object, no extra text."
    )

    raw = _call_ollama(prompt, expect_json=True)

    # Try to parse the response as JSON
    try:
        parsed = json.loads(raw)
        # Normalise: ensure all expected keys are present
        result = {
            "overview": parsed.get("overview", ""),
            "key_points": parsed.get("key_points", []),
            "action_items": parsed.get("action_items", []),
            "decisions": parsed.get("decisions", []),
            "next_steps": parsed.get("next_steps", []),
        }
        return result
    except (json.JSONDecodeError, TypeError):
        # Ollama returned free text — wrap it as a minimal structured object
        return {
            "overview": raw,
            "key_points": [],
            "action_items": [],
            "decisions": [],
            "next_steps": [],
        }


def generate_summary_from_conversation(conversation: List[Dict]) -> str:
    """
    Legacy helper: returns a free-text summary string.
    Kept for backward compatibility; new code should use generate_structured_summary.
    """
    _, transcript_text = _build_transcript_text(conversation)
    if not transcript_text:
        return "No conversation recorded."

    prompt = (
        "Below is a transcript of a meeting between human participants and an AI bot.\n\n"
        f"{transcript_text}\n\n"
        "Please write a concise meeting summary that includes:\n"
        "1. Main topics discussed\n"
        "2. Key decisions or conclusions\n"
        "3. Any action items mentioned\n\n"
        "Keep the summary clear and professional."
    )
    return _call_ollama(prompt)


def save_conversation_and_summarize(
    bot_id: str,
    conversation: List[Dict],
    meeting_url: str = "",
    bot_name: str = "",
    webhook_events: Optional[List[Dict]] = None,
) -> Path:
    """
    Save the full conversation and generate+store an AI structured summary.
    Called from meetingbaas.py when the pipeline exits.
    Also removes the .live.json file if it exists.
    """
    existing = load_summary(bot_id) or {}

    # If a named transcript was already stored (from the bot.completed webhook), use it
    # so the summary has real speaker names instead of generic "Human".
    named_transcript_raw = existing.get("_raw_named_transcript")  # stored temporarily below
    structured = generate_structured_summary(
        conversation=conversation,
        named_transcript=named_transcript_raw or None,
    )
    raw_summary = structured.get("overview", "")

    # Build numbered transcript array
    turns, _ = _build_transcript_text(conversation)
    transcript = [
        {
            "turn": i + 1,
            "speaker": "Human" if m["role"] == "user" else "Bot",
            "content": m["content"].strip(),
        }
        for i, m in enumerate(turns)
    ]

    data = {
        **existing,
        "bot_id": bot_id,
        "meeting_url": meeting_url or existing.get("meeting_url", ""),
        "bot_name": bot_name or existing.get("bot_name", ""),
        "ended_at": datetime.now(timezone.utc).isoformat(),
        "transcript": transcript,
        "structured_summary": structured,
        "raw_summary": raw_summary,
        "conversation": conversation,
    }
    # Remove internal helper key — not needed in the output file
    data.pop("_raw_named_transcript", None)

    if webhook_events:
        data["webhook_events"] = webhook_events

    path = save_summary(bot_id, data)

    # Clean up live transcript file now that the final summary is saved
    live = live_transcript_path(bot_id)
    if live.exists():
        try:
            live.unlink()
        except Exception:
            pass

    return path


def record_webhook_event(bot_id: str, event: Dict) -> None:
    """
    Append a webhook event to the bot's summary file.

    When the event is bot.completed MeetingBaas includes a diarised transcript with
    real participant names. We extract it, store it as named_transcript, and
    re-generate the structured summary with proper speaker attribution.
    """
    existing = load_summary(bot_id) or {"bot_id": bot_id, "webhook_events": []}
    events = existing.setdefault("webhook_events", [])
    events.append({"received_at": datetime.now(timezone.utc).isoformat(), **event})

    if event.get("event") == "bot.completed":
        event_data = event.get("data", {})
        existing["meeting_url"] = event_data.get("meeting_url", existing.get("meeting_url", ""))
        existing["raw_transcription_url"] = event_data.get("raw_transcription")
        existing["recording_url"] = event_data.get("recording")
        existing["ended_at"] = existing.get("ended_at") or datetime.now(timezone.utc).isoformat()

        # MeetingBaas transcript: list of {speaker, words:[{word,start,end}]}
        raw_named = event_data.get("transcript", [])
        if raw_named:
            named_turns, _ = _parse_named_transcript(raw_named)
            existing["named_transcript"] = named_turns
            # Stash raw format so save_conversation_and_summarize can use it if it runs later
            existing["_raw_named_transcript"] = raw_named

            # Re-generate the structured summary with real speaker names
            conversation = existing.get("conversation", [])
            updated_summary = generate_structured_summary(
                conversation=conversation,
                named_transcript=raw_named,
            )
            existing["structured_summary"] = updated_summary
            existing["raw_summary"] = updated_summary.get("overview", existing.get("raw_summary", ""))

    save_summary(bot_id, existing)
