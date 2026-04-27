import json
import logging
from enum import Enum
from typing import Any, Dict, Optional

import requests
from pydantic import BaseModel, Field

logger = logging.getLogger("meetingbaas-api")

MEETINGBAAS_API_BASE = "https://api.meetingbaas.com"


class RecordingMode(str, Enum):
    SPEAKER_VIEW = "speaker_view"
    GALLERY_VIEW = "gallery_view"
    AUDIO_ONLY = "audio_only"


class StreamingConfig(BaseModel):
    """
    WebSocket streaming configuration for MeetingBaas API v2.
    Field names and audio_frequency type differ from v1:
      v1: input/output (str), audio_frequency: "16khz"
      v2: input_url/output_url (uri str), audio_frequency: int (16000|24000|32000|48000)
    """

    input_url: str
    output_url: str
    audio_frequency: int = 16000  # valid: 16000, 24000, 32000, 48000


class MeetingBaasV2Request(BaseModel):
    """
    Request body for POST /v2/bots
    Reference: https://docs.meetingbaas.com/api-v2/reference/bots/create-bot
    """

    # Required
    meeting_url: str
    bot_name: str

    # Streaming
    streaming_enabled: bool = True
    streaming_config: Optional[StreamingConfig] = None

    # Optional
    recording_mode: RecordingMode = RecordingMode.SPEAKER_VIEW
    bot_image: Optional[str] = None
    entry_message: Optional[str] = None
    extra: Optional[Dict[str, Any]] = None
    webhook_url: Optional[str] = None
    deduplication_key: Optional[str] = None
    allow_multiple_bots: bool = True


def stringify_values(obj: Any) -> Any:
    """Recursively ensure all values are JSON-serializable."""
    if isinstance(obj, dict):
        return {k: stringify_values(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [stringify_values(item) for item in obj]
    elif isinstance(obj, (str, int, float, bool, type(None))):
        return obj
    else:
        return str(obj)


def create_meeting_bot(
    meeting_url: str,
    websocket_url: str,
    bot_id: str,
    persona_name: str,
    api_key: str,
    bot_image: Optional[str] = None,
    entry_message: Optional[str] = None,
    extra: Optional[Dict[str, Any]] = None,
    streaming_audio_frequency: str = "16khz",
    webhook_url: Optional[str] = None,
) -> Optional[str]:
    """
    Create a bot via MeetingBaas API v2 (POST /v2/bots).

    Returns:
        The bot_id string on success, None on failure.
    """
    if bot_image is not None:
        bot_image = str(bot_image)

    websocket_with_path = f"{websocket_url}/ws/{bot_id}"

    # Convert "16khz"/"24khz" strings to integer Hz values expected by v2
    freq_map = {"16khz": 16000, "24khz": 24000, "32khz": 32000, "48khz": 48000}
    audio_freq_int = freq_map.get(streaming_audio_frequency.lower(), 16000)

    request = MeetingBaasV2Request(
        meeting_url=meeting_url,
        bot_name=persona_name,
        streaming_enabled=True,
        streaming_config=StreamingConfig(
            input_url=websocket_with_path,
            output_url=websocket_with_path,
            audio_frequency=audio_freq_int,
        ),
        bot_image=bot_image,
        entry_message=entry_message,
        extra=extra,
        webhook_url=webhook_url,
        deduplication_key=f"{persona_name}-BaaS-{bot_id}",
    )

    config = stringify_values(request.model_dump(exclude_none=True))

    url = f"{MEETINGBAAS_API_BASE}/v2/bots"
    headers = {
        "Content-Type": "application/json",
        "x-meeting-baas-api-key": api_key,
    }

    try:
        logger.info(f"Creating MeetingBaas v2 bot for {meeting_url}")
        logger.debug(f"Request payload: {json.dumps(config)}")

        response = requests.post(url, json=config, headers=headers)

        if response.status_code == 201:
            data = response.json()
            created_bot_id = data.get("data", {}).get("bot_id")
            logger.info(f"Bot created with ID: {created_bot_id}")
            return created_bot_id
        else:
            logger.error(
                f"Failed to create bot: {response.status_code} - {response.text}"
            )
            return None
    except Exception as e:
        logger.error(f"Error creating bot: {str(e)}")
        return None


def leave_meeting_bot(bot_id: str, api_key: str) -> bool:
    """
    Make a bot leave a meeting via MeetingBaas API v2 (POST /v2/bots/:id/leave).

    Returns:
        True on success, False on failure.
    """
    url = f"{MEETINGBAAS_API_BASE}/v2/bots/{bot_id}/leave"
    headers = {
        "Content-Type": "application/json",
        "x-meeting-baas-api-key": api_key,
    }

    try:
        logger.info(f"Removing bot with ID: {bot_id}")
        response = requests.post(url, headers=headers)

        if response.status_code == 200:
            logger.info(f"Bot {bot_id} successfully left the meeting")
            return True
        else:
            logger.error(
                f"Failed to remove bot: {response.status_code} - {response.text}"
            )
            return False
    except Exception as e:
        logger.error(f"Error removing bot: {str(e)}")
        return False
