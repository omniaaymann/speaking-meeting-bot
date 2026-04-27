import asyncio
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from loguru import logger

from config.persona_utils import PersonaManager

load_dotenv()

SUPPORTED_LANGUAGES = [
    "English (en)",
    "French (fr)",
    "German (de)",
    "Spanish (es)",
    "Portuguese (pt)",
    "Chinese (zh)",
    "Japanese (ja)",
    "Hindi (hi)",
    "Italian (it)",
    "Korean (ko)",
    "Dutch (nl)",
    "Polish (pl)",
    "Russian (ru)",
    "Swedish (sv)",
    "Turkish (tr)",
]

# Static Kokoro voice catalog (54+ voices available; extend as needed)
KOKORO_VOICES: Dict[str, str] = {
    "MALE": "am_michael",
    "FEMALE": "af_heart",
    "NON-BINARY": "af_sky",
    "DEFAULT": "af_heart",
}


def match_voice_to_persona(
    persona_key: Optional[str] = None,
    language_code: str = "en",
    persona_details: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """
    Returns a Kokoro voice string for the given persona based on their gender field.
    No external API calls are made -- voice selection is fully local and deterministic.
    """
    persona = None
    if persona_details:
        persona = persona_details
        logger.info("Using provided persona details for voice matching.")
    elif persona_key:
        manager = PersonaManager()
        persona = manager.personas.get(persona_key)
        logger.info(f"Attempting to match voice for predefined persona: {persona_key}")

    if not persona:
        logger.error(f"Persona not found (key='{persona_key}').")
        return None

    gender = (persona.get("gender") or "DEFAULT").upper().replace("-", "-")
    # Normalise common variants
    if gender in ("MALE", "M"):
        gender = "MALE"
    elif gender in ("FEMALE", "F"):
        gender = "FEMALE"
    elif "NON" in gender or "NB" in gender:
        gender = "NON-BINARY"
    else:
        gender = "DEFAULT"

    voice = KOKORO_VOICES.get(gender, KOKORO_VOICES["DEFAULT"])
    logger.info(f"Matched persona '{persona.get('name', persona_key)}' -> Kokoro voice '{voice}' (gender: {gender})")
    return voice


class VoiceUtils:
    """Thin wrapper kept for backward-compatibility with existing callers."""

    def __init__(self):
        self.persona_manager = PersonaManager()

    async def match_voice_to_persona(
        self,
        persona_key: Optional[str] = None,
        language_code: str = "en",
        persona_details: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        return match_voice_to_persona(
            persona_key=persona_key,
            language_code=language_code,
            persona_details=persona_details,
        )

    async def update_persona_voice(self, persona_key: str, voice_id: str) -> bool:
        """Update the voice ID in a persona's data."""
        try:
            persona = self.persona_manager.personas.get(persona_key)
            if not persona:
                logger.error(f"Persona {persona_key} not found")
                return False

            persona["kokoro_voice"] = voice_id
            success = self.persona_manager.save_persona(persona_key, persona)
            if success:
                logger.success(f"Updated Kokoro voice for {persona_key}")
            return success
        except Exception as e:
            logger.error(f"Error updating persona voice: {e}")
            return False


def get_language_input() -> str:
    """Interactive prompt for selecting language"""
    print("\n=== Language Selection ===")
    print("Available languages:")
    for i, lang in enumerate(SUPPORTED_LANGUAGES, 1):
        print(f"{i}. {lang}")

    while True:
        try:
            choice = input(
                "\nSelect language number (default: 1 for English): "
            ).strip()
            if not choice:
                return "en"

            index = int(choice) - 1
            if 0 <= index < len(SUPPORTED_LANGUAGES):
                return SUPPORTED_LANGUAGES[index].split("(")[1].strip(")")
            print("Invalid selection. Please try again.")
        except ValueError:
            print("Please enter a valid number.")


async def main():
    """Main function for testing voice assignment."""
    voice_utils = VoiceUtils()
    for persona_key in voice_utils.persona_manager.personas:
        voice = await voice_utils.match_voice_to_persona(persona_key)
        if voice:
            await voice_utils.update_persona_voice(persona_key, voice)


if __name__ == "__main__":
    asyncio.run(main())
