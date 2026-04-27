import argparse
import asyncio
import json
import os
from datetime import datetime

# ── websockets v12+ compatibility shim ─────────────────────────────────────
# Pipecat's WebsocketClientOutputTransport references `websockets.State` which
# was moved to `websockets.connection.State` in websockets v12.  Restore the
# top-level alias so Pipecat works with v12/v13 without any code changes inside
# the pipecat package itself.
import websockets as _ws
if not hasattr(_ws, "State"):
    from websockets.connection import State as _WsState
    _ws.State = _WsState
# ────────────────────────────────────────────────────────────────────────────

import aiohttp
import pytz
from dotenv import load_dotenv
from pipecat.adapters.schemas.function_schema import FunctionSchema
from pipecat.adapters.schemas.tools_schema import ToolsSchema
from pipecat.audio.vad.silero import SileroVADAnalyzer, VADParams
from pipecat.frames.frames import LLMMessagesFrame, TextFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair, LLMUserAggregatorParams
from pipecat.serializers.protobuf import ProtobufFrameSerializer
from pipecat.services.kokoro.tts import KokoroTTSService
from pipecat.services.ollama.llm import OLLamaLLMService
from pipecat.services.whisper.stt import WhisperSTTService
from pipecat.transports.network.websocket_client import (
    WebsocketClientParams,
    WebsocketClientTransport,
)

from config.persona_utils import PersonaManager
from config.prompts import DEFAULT_SYSTEM_PROMPT
from meetingbaas_pipecat.utils.logger import configure_logger
import sys
import logging


from pipecat.services.llm_service import FunctionCallParams

load_dotenv(override=True)

logger = configure_logger()

KOKORO_VOICES = {
    "MALE": "am_michael",
    "FEMALE": "af_heart",
    "DEFAULT": "af_heart",
}

# Ensure logs are flushed immediately and are human-readable
handler = logging.StreamHandler(sys.stdout)
formatter = logging.Formatter('[%(asctime)s] %(levelname)s | %(name)s:%(funcName)s:%(lineno)d | %(message)s', datefmt='%Y-%m-%d %H:%M:%S')
handler.setFormatter(formatter)
handler.setLevel(logging.INFO)
logger.handlers = [handler]
logger.propagate = False

# Function to log and flush
def log_and_flush(level, msg):
    logger.log(level, msg)
    for h in logger.handlers:
        h.flush()

# Function tool implementations
async def get_weather(params: FunctionCallParams):
    """Get the current weather for a location."""
    arguments = params.arguments
    location = arguments["location"]
    format = arguments["format"]  # Default to Celsius if not specified
    unit = (
        "m" if format == "celsius" else "u"
    )  # "m" for metric, "u" for imperial in wttr.in

    url = f"https://wttr.in/{location}?format=%t+%C&{unit}"

    async with aiohttp.ClientSession() as session:
        async with session.get(url) as response:
            if response.status == 200:
                weather_data = await response.text()
                await params.result_callback(
                    f"The weather in {location} is currently {weather_data} ({format.capitalize()})."
                )
            else:
                await params.result_callback(
                    f"Failed to fetch the weather data for {location}."
                )


async def get_time(params: FunctionCallParams):
    """Get the current time for a location."""
    arguments = params.arguments
    location = arguments["location"]

    # Set timezone based on the provided location
    try:
        timezone = pytz.timezone(location)
        current_time = datetime.now(timezone)
        formatted_time = current_time.strftime("%Y-%m-%d %H:%M:%S")
        await params.result_callback(f"The current time in {location} is {formatted_time}.")
    except pytz.UnknownTimeZoneError:
        await params.result_callback(
            f"Invalid location specified. Could not determine time for {location}."
        )


async def main(
    meeting_url: str = "",
    persona_name: str = "Meeting Bot",
    entry_message: str = "Hello, I am the meeting bot",
    bot_image: str = "",
    streaming_audio_frequency: str = "24khz",
    websocket_url: str = "",
    enable_tools: bool = True,
    meetingbaas_bot_id: str = "",
):
    """
    Run the MeetingBaas bot with specified configurations

    Args:
        meeting_url: URL to join the meeting
        persona_name: Name to display for the bot
        entry_message: Message to send when joining
        bot_image: URL for bot avatar
        streaming_audio_frequency: Audio frequency for streaming (16khz or 24khz)
        websocket_url: Full WebSocket URL to connect to, including any path
        enable_tools: Whether to enable function tools like weather and time
    """
    log_and_flush(logging.INFO, f"[STARTUP] MeetingBaas bot launching with persona: {persona_name}")
    load_dotenv()

    if not websocket_url:
        log_and_flush(logging.ERROR, "[ERROR] WebSocket URL not provided")
        return
    log_and_flush(logging.INFO, f"[CONFIG] Using WebSocket URL: {websocket_url}")

    # Prefer the MeetingBaas bot ID passed explicitly (this is the same ID returned to
    # the caller from POST /bots, so summaries will be findable by that ID).
    # Fall back to extracting the internal client_id from the WebSocket URL.
    if meetingbaas_bot_id:
        bot_id = meetingbaas_bot_id
    else:
        parts = websocket_url.split("/")
        expected_local_port = os.getenv("PORT", "7014")
        if "localhost" in websocket_url and f":{expected_local_port}/pipecat/" in websocket_url:
            bot_id = parts[-1] if len(parts) > 3 else "unknown"
        elif "ngrok.io" in websocket_url or "ngrok-free.app" in websocket_url:
            bot_id = parts[-1] if len(parts) > 3 and parts[-2] == "pipecat" else "unknown"
        else:
            bot_id = parts[-1] if len(parts) > 3 else "unknown"
    log_and_flush(logging.INFO, f"[CONFIG] Using bot ID (for summaries): {bot_id}")


    output_sample_rate = 24000 if streaming_audio_frequency == "24khz" else 16000
    vad_sample_rate = 16000
    log_and_flush(logging.INFO, f"[CONFIG] Audio frequency: {streaming_audio_frequency} (output: {output_sample_rate}, VAD: {vad_sample_rate})")

    print("Event loop set for Pipecat:", asyncio.get_running_loop())

    # VAD is configured on LLMUserAggregatorParams (not on transport) as required
    # by the current Pipecat version.  min_volume is kept low (0.1) because
    # Google Meet audio arriving via MeetingBaas is often at a reduced level.
    _vad_analyzer = SileroVADAnalyzer(
        sample_rate=16000,
        params=VADParams(
            threshold=0.5,
            min_speech_duration_ms=250,
            min_silence_duration_ms=800,
            min_volume=0.1,
        ),
    )

    transport = WebsocketClientTransport(
        uri=websocket_url,
        params=WebsocketClientParams(
            audio_out_sample_rate=output_sample_rate,
            audio_out_enabled=True,
            add_wav_header=False,
            audio_in_enabled=True,
            audio_in_passthrough=True,
            serializer=ProtobufFrameSerializer(),
            timeout=300,
        ),
    )
    log_and_flush(logging.INFO, "[TRANSPORT] WebSocket transport initialized")
    log_and_flush(logging.INFO, f"[TRANSPORT] URI: {websocket_url}")
    log_and_flush(logging.INFO, f"[TRANSPORT] Audio out enabled: True, sample_rate: {output_sample_rate}")
    log_and_flush(logging.INFO, "[TRANSPORT] Audio in enabled: True, VAD sample_rate: 16000")

    # Add WebSocket connection event handlers for debugging
    @transport.event_handler("on_client_connected")
    async def on_client_connected(transport, client):
        log_and_flush(logging.INFO, "[WEBSOCKET] Client connected to WebSocket server")
        
    @transport.event_handler("on_client_disconnected") 
    async def on_client_disconnected(transport, client):
        log_and_flush(logging.INFO, "[WEBSOCKET] Client disconnected from WebSocket server")

    @transport.event_handler("on_connection_established")
    async def on_connection_established(transport):
        log_and_flush(logging.INFO, "[WEBSOCKET] WebSocket connection established successfully")
        
    @transport.event_handler("on_connection_error")
    async def on_connection_error(transport, error):
        log_and_flush(logging.ERROR, f"[WEBSOCKET] Connection error: {error}")

    persona_manager = PersonaManager()
    persona = persona_manager.get_persona(persona_name)
    if not persona:
        log_and_flush(logging.ERROR, f"[ERROR] Persona '{persona_name}' not found")
        return
    log_and_flush(logging.INFO, f"[PERSONA] Loaded persona: {persona_name}")

    additional_content = persona.get("additional_content", "")
    if additional_content:
        log_and_flush(logging.INFO, "[PERSONA] Found additional content for persona")
    else:
        log_and_flush(logging.INFO, "[PERSONA] No additional content found for persona")

    gender = persona.get("gender", "DEFAULT").upper()
    voice = KOKORO_VOICES.get(gender, KOKORO_VOICES["DEFAULT"])
    log_and_flush(logging.INFO, f"[PERSONA] Using Kokoro voice: {voice} (gender: {gender})")

    tts = KokoroTTSService(
        settings=KokoroTTSService.Settings(voice=voice),
    )
    log_and_flush(logging.INFO, f"[TTS] Kokoro TTS initialized with voice={voice}")

    llm = OLLamaLLMService(
        base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1"),
        settings=OLLamaLLMService.Settings(
            model=os.getenv("LOCAL_LLM_MODEL", "llama3.1:8b"),
        ),
    )
    log_and_flush(logging.INFO, f"[LLM] Ollama LLM initialized with model={os.getenv('LOCAL_LLM_MODEL', 'llama3.1:8b')}")

    if enable_tools:
        log_and_flush(logging.INFO, "[TOOLS] Registering function tools")
        llm.register_function("get_weather", get_weather)
        llm.register_function("get_time", get_time)

        # Define function schemas
        weather_function = FunctionSchema(
            name="get_weather",
            description="Get the current weather",
            properties={
                "location": {
                    "type": "string",
                    "description": "The city and state, e.g. San Francisco, CA",
                },
                "format": {
                    "type": "string",
                    "enum": ["celsius", "fahrenheit"],
                    "description": "The temperature unit to use. Infer this from the users location.",
                },
            },
            required=["location", "format"],
        )

        time_function = FunctionSchema(
            name="get_time",
            description="Get the current time for a specific location",
            properties={
                "location": {
                    "type": "string",
                    "description": "The location for which to retrieve the current time (e.g., 'Asia/Kolkata', 'America/New_York')",
                },
            },
            required=["location"],
        )

        # Create tools schema
        tools = ToolsSchema(standard_tools=[weather_function, time_function])
    else:
        log_and_flush(logging.INFO, "[TOOLS] Function tools are disabled")
        tools = None

    language = persona.get("language_code", "en-US")
    log_and_flush(logging.INFO, f"[PERSONA] Using language: {language}")

    stt = WhisperSTTService(
        device="cpu",
        compute_type="int8",
        settings=WhisperSTTService.Settings(
            model=os.getenv("LOCAL_STT_MODEL", "base"),
            language=language,
        ),
    )

    bot_name = persona_name or "Bot"
    log_and_flush(logging.INFO, f"[BOT] Using bot name: {bot_name}")

    # Create a more comprehensive system prompt
    system_content = persona["prompt"]

    # Add additional context if available
    if additional_content:
        system_content += f"\n\nYou are {persona_name}\n\n{DEFAULT_SYSTEM_PROMPT}\n\n"
        system_content += "You have the following additional context. USE IT TO INFORM YOUR RESPONSES:\n\n"
        system_content += additional_content
        system_content += "You are a meeting bot. You are in a meeting with a group of people. You are here to help the group. You are not the host of the meeting. You are not the organizer of the meeting. You are not the participant in the meeting. You are the meeting bot."
        system_content += "YOU ARE HELP TO HELP. KEEP IT SHORT. EVERYTHING YOU SAY WILL BE REPEATED BACK TO THE GROUP OUT LOUD so DO NOT add PUNCTUATION OR CAPS. JUST SAY WHAT YOU NEED TO SAY IN A CONCISE MANNER."


    # Set up messages
    messages = [
        {
            "role": "system",
            "content": system_content,
        },
    ]

    # Create the context object - with or without tools
    if enable_tools and tools:
        context = LLMContext(messages=messages, tools=tools)
    else:
        context = LLMContext(messages=messages)

    aggregator_pair = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(vad_analyzer=_vad_analyzer),
    )
    user_aggregator = aggregator_pair.user()
    assistant_aggregator = aggregator_pair.assistant()

    # Log pipeline step data
    def log_pipeline_step(step_name, data):
        log_and_flush(logging.INFO, f"[PIPELINE] Step: {step_name}, Type: {type(data)}, Data: {str(data)[:120]}")

    # Remove the LoggingStep wrapper - it doesn't properly proxy all methods
    # Instead, we'll log in the pipeline components themselves if needed
    
    pipeline = Pipeline([
        transport.input(),   # Add transport input to receive audio/data
        stt,
        user_aggregator,
        llm,
        tts,
        assistant_aggregator,
        transport.output(),  # Add transport output to send audio/data
    ])

    task = PipelineTask(pipeline, params=PipelineParams(
        allow_interruptions=True,
        check_dangling_tasks=True,
        audio_out_sample_rate=output_sample_rate,
    ))
    runner = PipelineRunner()

    # Add a simple test to verify TTS is working
    async def test_tts_output():
        log_and_flush(logging.INFO, "[TEST] Testing TTS output directly")
        try:
            # Try to generate some test audio
            test_text = "Testing TTS output"
            log_and_flush(logging.INFO, f"[TEST] Generating TTS for: {test_text}")
            # We'll let the pipeline handle this rather than calling TTS directly
            await task.queue_frames([TextFrame(test_text)])
            log_and_flush(logging.INFO, "[TEST] Test TTS frame queued")
        except Exception as e:
            log_and_flush(logging.ERROR, f"[TEST] TTS test failed: {e}")

    if entry_message:
        log_and_flush(logging.INFO, "[BOT] Bot will speak first with an introduction")
        initial_message = {"role": "user", "content": entry_message}
        async def queue_initial_message():
            log_and_flush(logging.INFO, "[BOT] Waiting 2 seconds before sending initial message")
            await asyncio.sleep(2)
            log_and_flush(logging.INFO, f"[BOT] Queuing initial message: {initial_message}")
            await task.queue_frames([LLMMessagesFrame([initial_message])])
            log_and_flush(logging.INFO, "[BOT] Initial greeting message queued successfully")
            
            # Also queue a simple TTS test
            await asyncio.sleep(1)
            await test_tts_output()
        asyncio.create_task(queue_initial_message())
    else:
        log_and_flush(logging.INFO, "[BOT] No entry message configured")

    # Background task: write context.messages to a .live.json file every 5 s
    # so that GET /transcript/live/{bot_id} can serve the running transcript.
    async def _live_transcript_writer():
        from pathlib import Path
        summaries_dir = Path("summaries")
        summaries_dir.mkdir(exist_ok=True)
        live_path = summaries_dir / f"{bot_id}.live.json"
        speaker_file = summaries_dir / f"{bot_id}.speaker.json"
        # Maps turn index → human-readable speaker name captured at the moment the
        # turn was first detected. The main server process writes the current speaker
        # to speaker_file whenever a participant's isSpeaking flag changes.
        speaker_map: dict[int, str] = {}
        last_count = 0
        while True:
            await asyncio.sleep(5)
            try:
                messages = context.messages if hasattr(context, "messages") else []
                turns = [
                    m for m in messages
                    if m.get("role") in ("user", "assistant") and m.get("content", "").strip()
                ]
                if len(turns) != last_count:
                    # For each newly detected user turn, snapshot the current speaker.
                    for i in range(last_count, len(turns)):
                        if turns[i].get("role") == "user" and i not in speaker_map:
                            try:
                                data = json.loads(speaker_file.read_text(encoding="utf-8"))
                                speaker_map[i] = data.get("current_speaker") or "Human"
                            except Exception:
                                speaker_map[i] = "Human"
                    last_count = len(turns)
                    live_data = {
                        "bot_id": bot_id,
                        "updated_at": datetime.utcnow().isoformat() + "Z",
                        "turn_count": len(turns),
                        "transcript": [
                            {
                                "turn": i + 1,
                                "speaker": (
                                    speaker_map.get(i, "Human")
                                    if m["role"] == "user"
                                    else (bot_name or "Bot")
                                ),
                                "content": m["content"].strip(),
                            }
                            for i, m in enumerate(turns)
                        ],
                    }
                    live_path.write_text(
                        json.dumps(live_data, indent=2, ensure_ascii=False), encoding="utf-8"
                    )
            except Exception:
                pass  # Never crash the main pipeline

    live_writer_task = asyncio.create_task(_live_transcript_writer())

    try:
        log_and_flush(logging.INFO, "[RUN] Starting pipeline runner...")
        log_and_flush(logging.INFO, f"[RUN] Pipeline components: {[type(c).__name__ for c in pipeline._processors]}")
        log_and_flush(logging.INFO, "[RUN] Running pipeline with integrated transport...")
        await runner.run(task)
    except Exception as e:
        log_and_flush(logging.ERROR, f"[ERROR] Exception in pipeline: {e}")
        import traceback
        log_and_flush(logging.ERROR, f"[ERROR] Traceback: {traceback.format_exc()}")
        raise
    finally:
        # Stop the live transcript writer
        live_writer_task.cancel()
        try:
            await live_writer_task
        except asyncio.CancelledError:
            pass

        # Save conversation and generate structured summary when pipeline ends
        try:
            conversation = context.messages if hasattr(context, "messages") else []
            if any(m.get("role") in ("user", "assistant") for m in conversation):
                from app.services.summary_service import save_conversation_and_summarize
                saved_path = save_conversation_and_summarize(
                    bot_id=bot_id,
                    conversation=conversation,
                    meeting_url="",
                    bot_name=persona_name,
                )
                log_and_flush(logging.INFO, f"[SUMMARY] Conversation saved to {saved_path}")
            else:
                log_and_flush(logging.INFO, "[SUMMARY] No conversation to save")
        except Exception as e:
            log_and_flush(logging.ERROR, f"[SUMMARY] Failed to save conversation: {e}")


if __name__ == "__main__":
    # Parse command line arguments
    parser = argparse.ArgumentParser(description="Run a MeetingBaas bot")
    parser.add_argument("--meeting-url", help="URL of the meeting to join")
    parser.add_argument(
        "--persona-name", default="Meeting Bot", help="Name to display for the bot"
    )
    parser.add_argument(
        "--entry-message",
        default="Hello, I am the meeting bot",
        help="Message to send when joining",
    )
    parser.add_argument("--bot-image", default="", help="URL for bot avatar")
    parser.add_argument(
        "--streaming-audio-frequency",
        default="16khz",
        choices=["16khz", "24khz"],
        help="Audio frequency for streaming (16khz or 24khz)",
    )
    parser.add_argument(
        "--websocket-url", help="Full WebSocket URL to connect to, including any path"
    )
    parser.add_argument(
        "--enable-tools",
        action="store_true",
        help="Enable function tools like weather and time",
    )
    parser.add_argument("--client-id", help="Internal client ID for the bot")
    parser.add_argument("--persona-data-json", help="Persona data as JSON string (legacy; prefer --persona-data-file)")
    parser.add_argument("--persona-data-file", help="Path to a JSON file containing persona data")
    parser.add_argument("--api-key", help="API key for authentication")
    parser.add_argument("--meetingbaas-bot-id", help="MeetingBaas bot ID")

    args = parser.parse_args()

    # Determine persona name from persona data (file takes priority over inline JSON)
    persona_name = args.persona_name
    persona_data_raw = None

    if args.persona_data_file:
        try:
            import json as _json
            import os as _os
            with open(args.persona_data_file, "r", encoding="utf-8") as _f:
                persona_data_raw = _json.load(_f)
            # Clean up the temp file immediately after reading
            try:
                _os.remove(args.persona_data_file)
            except Exception:
                pass
        except Exception as e:
            print(f"Error reading persona data file: {e}")
    elif args.persona_data_json:
        try:
            import json as _json
            persona_data_raw = _json.loads(args.persona_data_json)
        except Exception as e:
            print(f"Error parsing persona data JSON: {e}")

    if persona_data_raw:
        try:
            from config.persona_utils import PersonaManager
            pm = PersonaManager()
            # Try to find the folder name matching this persona's display name
            for folder_name, data in pm.personas.items():
                if data.get("name") == persona_data_raw.get("name"):
                    persona_name = folder_name
                    break
        except Exception as e:
            print(f"Error resolving persona name: {e}")

    # Run the bot
    asyncio.run(
        main(
            meeting_url=args.meeting_url,
            persona_name=persona_name,
            entry_message=args.entry_message,
            bot_image=args.bot_image,
            streaming_audio_frequency=args.streaming_audio_frequency,
            websocket_url=args.websocket_url,
            enable_tools=args.enable_tools,
            meetingbaas_bot_id=args.meetingbaas_bot_id or "",
        )
    )
