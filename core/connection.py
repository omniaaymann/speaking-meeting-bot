"""Connection management for WebSocket clients and Pipecat processes."""

import json
import subprocess
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

from fastapi import WebSocket

from meetingbaas_pipecat.utils.logger import logger

_MEETING_DETAILS_FILE = Path("meeting_details.json")


class _PersistentMeetingDetails:
    """
    Drop-in replacement for a plain dict that auto-saves to / loads from
    meeting_details.json on every mutation.

    On server restart the file is re-read, so MeetingBaas WebSocket
    reconnects can look up their client IDs even after the process restarts.

    Tuple layout per entry:
        (meeting_url, persona_name, meetingbaas_bot_id, enable_tools, streaming_audio_frequency)
    """

    def __init__(self) -> None:
        self._data: Dict[str, list] = {}
        self._load()

    # ------------------------------------------------------------------ I/O
    def _load(self) -> None:
        if _MEETING_DETAILS_FILE.exists():
            try:
                raw = json.loads(_MEETING_DETAILS_FILE.read_text(encoding="utf-8"))
                self._data = {k: list(v) for k, v in raw.items()}
                if self._data:
                    logger.info(
                        f"Restored {len(self._data)} meeting(s) from {_MEETING_DETAILS_FILE}"
                    )
            except Exception as e:
                logger.warning(f"Could not load {_MEETING_DETAILS_FILE}: {e}")
                self._data = {}

    def _save(self) -> None:
        try:
            _MEETING_DETAILS_FILE.write_text(
                json.dumps(self._data, indent=2), encoding="utf-8"
            )
        except Exception as e:
            logger.warning(f"Could not save {_MEETING_DETAILS_FILE}: {e}")

    # --------------------------------------------------------- dict interface
    def __setitem__(self, key: str, value: tuple) -> None:
        self._data[key] = list(value)
        self._save()

    def __getitem__(self, key: str) -> tuple:
        return tuple(self._data[key])

    def __delitem__(self, key: str) -> None:
        del self._data[key]
        self._save()

    def __contains__(self, key: object) -> bool:
        return key in self._data

    def __len__(self) -> int:
        return len(self._data)

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def get(self, key: str, default=None):
        v = self._data.get(key)
        return tuple(v) if v is not None else default

    def items(self):
        return {k: tuple(v) for k, v in self._data.items()}.items()

    def keys(self):
        return self._data.keys()

    def values(self):
        return [tuple(v) for v in self._data.values()]

    def pop(self, key: str, *args):
        result = self._data.pop(key, *args)
        self._save()
        return tuple(result) if isinstance(result, list) else result


# Global dictionary to store meeting details for each client
# client_id -> (meeting_url, persona_name, meetingbaas_bot_id, enable_tools, streaming_audio_frequency)
MEETING_DETAILS = _PersistentMeetingDetails()

# Global dictionary to store Pipecat processes (not persisted — processes die on restart)
PIPECAT_PROCESSES: Dict[str, subprocess.Popen] = {}  # client_id -> process


class ConnectionRegistry:
    """Manages WebSocket connections for clients and Pipecat."""

    def __init__(self, logger=logger):
        self.active_connections: Dict[str, WebSocket] = {}
        self.pipecat_connections: Dict[str, WebSocket] = {}
        self.logger = logger

    async def connect(
        self, websocket: WebSocket, client_id: str, is_pipecat: bool = False
    ):
        """Register a new connection."""
        await websocket.accept()
        if is_pipecat:
            self.pipecat_connections[client_id] = websocket
            self.logger.info(f"Pipecat client {client_id} connected")
        else:
            self.active_connections[client_id] = websocket
            self.logger.info(f"Client {client_id} connected")

    async def disconnect(self, client_id: str, is_pipecat: bool = False):
        """Remove a connection and close the websocket."""
        try:
            # First, remove the connection from our dictionaries before attempting to close it
            if is_pipecat:
                if client_id in self.pipecat_connections:
                    websocket = self.pipecat_connections.pop(client_id)
                    # Try to close it if possible
                    try:
                        await websocket.close(code=1000, reason="Bot disconnected")
                    except Exception as e:
                        # It's normal for this to fail if the connection is already closed
                        self.logger.debug(
                            f"Could not close Pipecat WebSocket for {client_id}: {e}"
                        )
                    self.logger.info(f"Pipecat client {client_id} disconnected")
            else:
                if client_id in self.active_connections:
                    websocket = self.active_connections.pop(client_id)
                    # Try to close it if possible
                    try:
                        await websocket.close(code=1000, reason="Bot disconnected")
                    except Exception as e:
                        # It's normal for this to fail if the connection is already closed
                        self.logger.debug(
                            f"Could not close client WebSocket for {client_id}: {e}"
                        )
                    self.logger.info(f"Client {client_id} disconnected")
        except Exception as e:
            # This should rarely happen now, but just in case
            self.logger.debug(f"Error during disconnect for {client_id}: {e}")

    def get_client(self, client_id: str) -> Optional[WebSocket]:
        """Get a client connection by ID."""
        return self.active_connections.get(client_id)

    def get_pipecat(self, client_id: str) -> Optional[WebSocket]:
        """Get a Pipecat connection by ID."""
        return self.pipecat_connections.get(client_id)


# Create a singleton instance
registry = ConnectionRegistry()
