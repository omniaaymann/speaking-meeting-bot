"""WebSocket routes for the Speaking Meeting Bot API."""

import asyncio
import json
from pathlib import Path

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from core.connection import MEETING_DETAILS, PIPECAT_PROCESSES, registry
from core.process import start_pipecat_process, terminate_process_gracefully
from core.router import router as message_router
from meetingbaas_pipecat.utils.logger import logger
from utils.ngrok import LOCAL_DEV_MODE, log_ngrok_status, release_ngrok_url

websocket_router = APIRouter()


def find_client_id_by_meetingbaas_bot_id(meetingbaas_bot_id: str) -> str | None:
    """Look up the internal client_id by MeetingBaas bot_id."""
    for internal_id, details in MEETING_DETAILS.items():
        if len(details) > 2 and details[2] == meetingbaas_bot_id:
            return internal_id
    return None


@websocket_router.websocket("/ws/{client_id}")
async def websocket_endpoint(websocket: WebSocket, client_id: str):
    """Handle WebSocket connections from clients."""
    await registry.connect(websocket, client_id)
    logger.info(f"Client {client_id} connected")

    # Clear any stale closing flag so a reconnected client can send/receive again.
    message_router.unmark_closing(client_id)

    try:
        # Get meeting details from our in-memory storage
        # First try direct lookup, then try to find by MeetingBaas bot_id
        internal_client_id = client_id
        if client_id not in MEETING_DETAILS:
            # MeetingBaas might be connecting with its own bot_id instead of our internal client_id
            internal_client_id = find_client_id_by_meetingbaas_bot_id(client_id)
            if internal_client_id:
                logger.info(f"Found internal client_id {internal_client_id} for MeetingBaas bot_id {client_id}")
            else:
                logger.error(f"No meeting details found for client {client_id}")
                await websocket.close(code=1008, reason="Missing meeting details")
                return

        # Get stored meeting details with fallbacks to ensure compatibility
        meeting_details = MEETING_DETAILS[internal_client_id]
        meeting_url = meeting_details[0] if len(meeting_details) > 0 else None
        persona_name = meeting_details[1] if len(meeting_details) > 1 else None
        meetingbaas_bot_id = meeting_details[2] if len(meeting_details) > 2 else None
        enable_tools = meeting_details[3] if len(meeting_details) > 3 else False

        # Default to 16khz if not specified
        streaming_audio_frequency = (
            meeting_details[4] if len(meeting_details) > 4 else "16khz"
        )

        logger.info(
            f"Retrieved meeting details for {internal_client_id}: {meeting_url}, {persona_name}, {meetingbaas_bot_id}, {enable_tools}, {streaming_audio_frequency}"
        )

        # Check if a Pipecat process is already running for this client
        if (
            internal_client_id in PIPECAT_PROCESSES
            and PIPECAT_PROCESSES[internal_client_id].poll() is None
        ):
            logger.info(f"Pipecat process already running for client {internal_client_id}")
        else:
            # Start Pipecat process if not already running
            pipecat_websocket_url = f"ws://localhost:7014/pipecat/{internal_client_id}"
            process = start_pipecat_process(
                client_id=internal_client_id,
                websocket_url=pipecat_websocket_url,
                meeting_url=meeting_url,
                persona_data={"name": persona_name},
                streaming_audio_frequency=streaming_audio_frequency,
                enable_tools=enable_tools,
                api_key="",
                meetingbaas_bot_id=meetingbaas_bot_id or "",
            )

            # Store the process for cleanup
            PIPECAT_PROCESSES[internal_client_id] = process

        # Process messages - route to Pipecat using internal_client_id
        while True:
            try:
                message = await websocket.receive()
            except RuntimeError as e:
                if "Cannot call \"receive\" once a disconnect message has been received" in str(e):
                    logger.info(f"WebSocket for client {client_id} closed by client.")
                    break
                raise

            # logger.info(f"Received message type: {type(message)}, keys: {list(message.keys())}")
            if "bytes" in message:
                audio_data = message["bytes"]
                logger.debug(
                    f"Received audio data ({len(audio_data)} bytes) from client {client_id}"
                )
                # Route to Pipecat using internal_client_id
                await message_router.send_to_pipecat(audio_data, internal_client_id)
            elif "text" in message:
                text_data = message["text"]
                logger.info(
                    f"Received text message from client {client_id}: {text_data[:100]}..."
                )
                # Parse participant status to track the current human speaker in real-time.
                # MeetingBaas sends arrays like:
                #   [{"name":"BaaS onboarder","id":1,"isSpeaking":false},
                #    {"name":"Omnia Ayman","id":2,"isSpeaking":true}]
                # We write whoever has isSpeaking=true (and isn't the bot) to a small
                # file so the Pipecat subprocess can label transcript turns by name.
                if meetingbaas_bot_id:
                    try:
                        participants = json.loads(text_data)
                        if isinstance(participants, list):
                            current_speaker = None
                            for p in participants:
                                if p.get("isSpeaking") and p.get("name") and p.get("name") != persona_name:
                                    current_speaker = p["name"]
                                    break
                            if current_speaker:
                                speaker_path = Path("summaries") / f"{meetingbaas_bot_id}.speaker.json"
                                speaker_path.parent.mkdir(exist_ok=True)
                                speaker_path.write_text(
                                    json.dumps({"current_speaker": current_speaker}),
                                    encoding="utf-8",
                                )
                    except Exception:
                        pass
    except WebSocketDisconnect:
        logger.info(f"WebSocket disconnected for client {client_id}")
    except Exception as e:
        logger.error(f"Error in WebSocket connection: {e} (repr: {repr(e)})")
    finally:
        # Keep both MEETING_DETAILS and the Pipecat process alive across
        # MeetingBaas disconnects. MeetingBaas will reconnect after a timeout;
        # we want Pipecat's models to already be loaded when it does.
        #
        # Cleanup only happens when DELETE /bots/{id} is called explicitly.
        #
        # However, if Pipecat has already exited on its own (pipeline finished),
        # clean it up so a fresh process can start on the next reconnect.
        if internal_client_id in PIPECAT_PROCESSES:
            process = PIPECAT_PROCESSES[internal_client_id]
            if process and process.poll() is not None:
                # Process already exited — remove the stale entry
                PIPECAT_PROCESSES.pop(internal_client_id, None)
                logger.info(f"Pipecat process for {internal_client_id} already exited; removed")
            else:
                logger.info(
                    f"Keeping Pipecat process alive for {internal_client_id} "
                    "(MeetingBaas will reconnect)"
                )

        # Mark client as closing to prevent stale message forwarding during
        # the gap between disconnect and reconnect.
        message_router.mark_closing(internal_client_id)

        # Gracefully disconnect - wrapping in try/except to handle already closed connections
        try:
            await registry.disconnect(client_id)
            logger.info(f"Client {client_id} disconnected")
        except Exception as e:
            # Only log at debug level since this is expected during abrupt disconnections
            logger.debug(f"Error disconnecting client {client_id}: {e}")

        # Release ngrok URL
        if LOCAL_DEV_MODE:
            release_ngrok_url(client_id)
            log_ngrok_status()


@websocket_router.websocket("/pipecat/{client_id}")
async def pipecat_websocket(websocket: WebSocket, client_id: str):
    """Handle WebSocket connections from Pipecat."""
    await registry.connect(websocket, client_id, is_pipecat=True)
    try:
        while True:
            message = await websocket.receive()
            if "bytes" in message:
                data = message["bytes"]
                logger.debug(
                    f"Received binary data ({len(data)} bytes) from Pipecat client {client_id}"
                )
                # Forward Pipecat messages to client with conversion
                await message_router.send_from_pipecat(data, client_id)
            elif "text" in message:
                data = message["text"]
                logger.info(
                    f"Received text message from Pipecat client {client_id}: {data[:100]}..."
                )
    except WebSocketDisconnect:
        logger.info(f"Pipecat WebSocket disconnected for client {client_id}")
    except Exception as e:
        logger.error(
            f"Error in Pipecat WebSocket handler for client {client_id}: {str(e)}"
        )
    finally:
        # Mark client as closing before disconnecting
        message_router.mark_closing(client_id)

        try:
            await registry.disconnect(client_id, is_pipecat=True)
            logger.info(f"Pipecat client {client_id} disconnected")
        except Exception as e:
            # Log at debug level since this can happen during normal shutdown
            logger.debug(f"Error disconnecting Pipecat client {client_id}: {e}")

        # Release ngrok URL
        if LOCAL_DEV_MODE:
            release_ngrok_url(client_id)
            log_ngrok_status()
