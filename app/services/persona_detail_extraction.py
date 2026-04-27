import json
import os
import re
from typing import Any, Dict, Optional

import openai
from loguru import logger


async def extract_persona_details_from_prompt(
    prompt_text: str,
) -> Dict[str, Any]:
    """
    Analyzes a prompt to extract persona details like name, gender, description, and characteristics.
    Uses the local Ollama LLM via its OpenAI-compatible endpoint.
    """
    prompt = f'''Analyze the following text prompt and extract the persona's name, gender, a brief description for image generation, and a list of characteristics.
If no explicit name is mentioned, generate a concise, descriptive name that clearly indicates the persona's role or key trait, based on the description and characteristics. This name should *not* be a personal name unless explicitly provided in the prompt. For example, if the description is about an interviewer, the name could be 'Interviewer Bot'.

Prompt: {prompt_text}

Extract the information in the following JSON format. If a field cannot be determined, use null or an empty list.
IMPORTANT: Respond with ONLY valid raw JSON, no markdown fences, no extra text.
{{
    "name": "string or null",
    "gender": "male, female, non-binary, or null",
    "description": "string or null",
    "characteristics": ["string", ...]
}}

JSON Output:'''

    ollama_base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1")
    local_model = os.getenv("LOCAL_LLM_MODEL", "llama3.1:8b")

    try:
        client = openai.AsyncOpenAI(
            api_key="ollama",
            base_url=ollama_base_url,
        )

        response = await client.chat.completions.create(
            model=local_model,
            messages=[
                {"role": "system", "content": "You are a helpful assistant that extracts structured data and responds only with valid JSON."},
                {"role": "user", "content": prompt},
            ],
        )

        content = response.choices[0].message.content
        if content:
            # Strip markdown fences if the model wrapped the JSON
            content = re.sub(r"^```(?:json)?\s*", "", content.strip(), flags=re.IGNORECASE)
            content = re.sub(r"\s*```$", "", content.strip())

            extracted_data = json.loads(content)

            # Apply default values and handle nulls/empty strings
            extracted_data["name"] = extracted_data.get("name") or "Bot"
            extracted_data["gender"] = extracted_data.get("gender") or "male"
            extracted_data["description"] = extracted_data.get("description") or prompt_text

            # Ensure characteristics is a list, default to empty list if null or not list
            characteristics = extracted_data.get("characteristics")
            extracted_data["characteristics"] = characteristics if isinstance(characteristics, list) else []

            return extracted_data
        else:
            logger.warning("LLM returned empty content for persona details extraction.")
            return None

    except json.JSONDecodeError as e:
        logger.error(f"Failed to parse JSON from LLM response: {e}")
        return None
    except openai.AuthenticationError as e:
        logger.error(f"Authentication Error connecting to Ollama: {e}. Check OLLAMA_BASE_URL.")
        return None
    except Exception as e:
        logger.error(f"Error during LLM persona details extraction: {e}")
        return None
