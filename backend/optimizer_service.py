"""
TaskPilot Code Optimizer - Gemini AI Service
--------------------------------------------
Provides AI-powered code optimization using the Google Gemini Python SDK (`google-genai`).

This service:
1. Loads configuration reliably relative to the backend directory via python-dotenv.
2. Uses GEMINI_MODEL from .env with a fallback to 'gemini-3.8-flash'.
3. Safely initializes the Gemini client without redundant configuration loading or credential exposure.
4. Constructs a structured prompt instructing the model to clean redundant code while preserving functionality.
5. Strictly validates model responses using Pydantic (rejecting missing fields, invalid types, and empty code).
6. Handles temporary 503 errors and API outages gracefully without exposing sensitive keys or entering loops.
"""

import os
import re
import sys
import json
import logging
from pathlib import Path
from typing import Dict, Any, List, Optional
from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator
from google import genai
from google.genai import types, errors

# Configure logger
logger = logging.getLogger("taskpilot.optimizer_service")

# Reliable environment loading: resolve .env relative to this file's directory
ENV_PATH = Path(__file__).resolve().parent / ".env"
if not getattr(sys, "frozen", False):  # never in the packaged desktop backend
    load_dotenv(dotenv_path=ENV_PATH)

# Default fallback model if not explicitly configured in .env
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"


# ---------------------------------------------------------------------------
# Strict Pydantic Response Schema
# ---------------------------------------------------------------------------

class OptimizationResult(BaseModel):
    """
    Schema for structured JSON returned by the Gemini optimization model.
    All fields are strictly typed and required.
    """
    optimized_code: str = Field(
        description="The cleaned and optimized code with identical external behavior."
    )
    changes: List[str] = Field(
        description="List of specific, meaningful modifications made to the code."
    )
    warnings: List[str] = Field(
        description="List of warnings, potential risks, or uncertainties about the code."
    )
    summary: str = Field(
        description="A concise summary of the optimizations performed."
    )

    @field_validator("optimized_code")
    @classmethod
    def validate_optimized_code_not_empty(cls, value: str) -> str:
        """
        Rejects an empty or whitespace-only optimized_code string.
        """
        if not value or not value.strip():
            raise ValueError("optimized_code cannot be empty or whitespace-only.")
        return value


# ---------------------------------------------------------------------------
# Client Initialization & Credential Safety
# ---------------------------------------------------------------------------

def get_gemini_config() -> Dict[str, str]:
    """
    Reads the Gemini API key and model name from the environment.
    Uses 'gemini-3.8-flash' as the fallback model if GEMINI_MODEL is not set.
    Raises ValueError if GEMINI_API_KEY is missing or blank.
    """
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL

    if not api_key:
        raise ValueError(
            "GEMINI_API_KEY is not configured in backend/.env. "
            "Please provide a valid Gemini API key to use the Code Optimizer."
        )

    return {
        "api_key": api_key,
        "model": model,
    }


def get_gemini_client(api_key: Optional[str] = None) -> genai.Client:
    """
    Creates and returns a Google Gemini client safely with an explicit timeout.
    Accepts an optional pre-loaded api_key to avoid duplicate configuration reads.
    Configures an explicit 50-second (50000 ms) request timeout via types.HttpOptions.
    """
    if not api_key:
        config = get_gemini_config()
        api_key = config["api_key"]

    http_options = types.HttpOptions(timeout=50000)
    return genai.Client(api_key=api_key, http_options=http_options)


def sanitize_error_message(error: Exception, api_key: Optional[str] = None) -> str:
    """
    Sanitizes an exception message to prevent accidental exposure of the API key,
    and maps common API error codes (e.g., 503, 429, 401, 403, timeouts) to user-friendly messages.
    """
    raw_message = str(error)

    # Redact API key if it appears anywhere in the raw error string
    if api_key and api_key in raw_message:
        raw_message = raw_message.replace(api_key, "[REDACTED_API_KEY]")

    # Check for temporary service unavailability (503 / UNAVAILABLE)
    if "503" in raw_message or "UNAVAILABLE" in raw_message or "temporarily unavailable" in raw_message.lower():
        return (
            "The Gemini AI service is currently experiencing temporary high demand or unavailability (503). "
            "Please wait a few moments and try your request again."
        )

    # Check for rate limits (429 / RESOURCE_EXHAUSTED)
    if "429" in raw_message or "RESOURCE_EXHAUSTED" in raw_message:
        return (
            "Gemini API rate limit exceeded. Please wait a moment before sending another optimization request."
        )

    # Check for authentication or permission issues (401, 403)
    if "401" in raw_message or "403" in raw_message or "API_KEY_INVALID" in raw_message:
        return (
            "Authentication failed with the Gemini API. Please verify that your GEMINI_API_KEY is valid."
        )

    # Check for timeout errors
    if "timeout" in raw_message.lower() or "timed out" in raw_message.lower():
        return (
            "The Gemini AI service timed out while processing the request (50 seconds). "
            "Please try again or submit a smaller code snippet."
        )

    return f"Gemini API error: {raw_message}"


# ---------------------------------------------------------------------------
# Prompt Construction
# ---------------------------------------------------------------------------

def build_optimization_prompt(code: str, language: str = "Auto Detect", context: str = "") -> str:
    """
    Constructs a clear, safety-oriented prompt instructing the model how to
    optimize code without altering external behavior.
    """
    prompt_sections = [
        "You are an expert static analysis and code optimization engine for TaskPilot.",
        "Your task is to analyze and optimize the user's source code safely and conservatively.",
        "",
        "### STRICT OPTIMIZATION RULES:",
        "1. PRESERVE FUNCTIONALITY: The optimized code MUST maintain the exact same functionality, inputs, outputs, and edge-case behavior as the original code.",
        "2. DO NOT REMOVE REQUIRED CODE: Never remove required framework entry points, public exports, component interfaces, state variables, configuration blocks, or essential dependencies.",
        "3. REMOVE DEAD/REDUNDANT CODE SAFELY: Remove unused imports, unreferenced local variables, duplicated helper functions, and dead logic branches where safe.",
        "4. IMPROVE CODE HEALTH: Enhance readability, maintainability, and minor performance where reasonably possible (e.g., modern syntax, simplifying overly complex expressions).",
        "5. EXPLAIN EVERY CHANGE: Record every concrete modification in the 'changes' list.",
        "6. FLAG UNCERTAINTIES: If code cannot be safely removed or depends on external runtime behavior, preserve it and explain the ambiguity in the 'warnings' list.",
        "7. SAFETY FIRST: Never attempt to execute or run the user's code. Only perform static code analysis.",
        "",
        f"Target Language: {language if language else 'Auto Detect'}",
    ]

    if context and context.strip():
        prompt_sections.append(f"User Project Context: {context.strip()}")

    prompt_sections.extend([
        "",
        "### SOURCE CODE TO OPTIMIZE:",
        "```",
        code,
        "```",
        "",
        "Return your response as a valid JSON object matching the required schema with keys: 'optimized_code', 'changes', 'warnings', and 'summary'."
    ])

    return "\n".join(prompt_sections)


# ---------------------------------------------------------------------------
# Strict Response Parsing & Validation
# ---------------------------------------------------------------------------

def validate_and_parse_response(response_text: str) -> Dict[str, Any]:
    """
    Parses and strictly validates the raw JSON response returned by the model.

    - Strips markdown code fences (```json ... ``` or ``` ... ```) cleanly.
    - Uses Pydantic's OptimizationResult.model_validate to enforce strict schema types.
    - Rejects missing fields, invalid data types, and empty/whitespace-only optimized_code.
    - Returns the validated model as a dictionary.

    Raises:
        ValueError: If JSON parsing fails or schema validation fails.
    """
    if not response_text or not response_text.strip():
        raise ValueError("The AI model returned an empty response. Optimization could not be completed.")

    cleaned_text = response_text.strip()

    # Cleanly strip optional markdown code fences without removing internal content
    fence_pattern = r"^```(?:json)?\s*\n?(.*?)\n?```$"
    match = re.match(fence_pattern, cleaned_text, flags=re.DOTALL)
    if match:
        cleaned_text = match.group(1).strip()

    try:
        parsed_data = json.loads(cleaned_text)
    except json.JSONDecodeError as err:
        raise ValueError(
            f"Failed to parse AI response as valid JSON: {err.msg}. "
            "The model output could not be formatted properly."
        )

    if not isinstance(parsed_data, dict):
        raise ValueError("Invalid AI response structure: expected a JSON object.")

    # Strict Pydantic validation: enforces field types, required fields, and non-empty code
    try:
        validated_model = OptimizationResult.model_validate(parsed_data)
    except Exception as validation_err:
        raise ValueError(f"AI response failed schema validation: {validation_err}")

    return validated_model.model_dump()


# ---------------------------------------------------------------------------
# Main Optimization Function
# ---------------------------------------------------------------------------

def optimize_code(code: str, language: str = "Auto Detect", context: str = "") -> Dict[str, Any]:
    """
    Optimizes source code using Google Gemini.

    Args:
        code: The original source code string to optimize.
        language: Programming language of the code (default: 'Auto Detect').
        context: Optional user description of the project requirements.

    Returns:
        dict: A strictly validated dictionary containing:
            - 'optimized_code': str
            - 'changes': List[str]
            - 'warnings': List[str]
            - 'summary': str

    Raises:
        ValueError: For missing input code or invalid model response structure.
        RuntimeError: For Gemini API errors (e.g. 503, authentication, rate limits).
    """
    if not code or not code.strip():
        raise ValueError("Code parameter is empty. Please provide code to optimize.")

    # 1. Retrieve configuration once
    config = get_gemini_config()
    api_key = config["api_key"]
    model_name = config["model"]

    # 2. Instantiate client using the retrieved key (no duplicate config reads)
    client = get_gemini_client(api_key=api_key)

    # 3. Build the structured optimization prompt
    prompt = build_optimization_prompt(code=code, language=language, context=context)

    # 4. Configure structured JSON output using Gemini's native schema support
    generate_config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=OptimizationResult,
        temperature=0.2,  # Low temperature for deterministic, conservative transformations
    )

    # 5. Invoke the model with single-attempt error handling (no infinite loops)
    try:
        response = client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=generate_config,
        )
    except errors.APIError as api_err:
        sanitized = sanitize_error_message(api_err, api_key=api_key)
        logger.error("Gemini API error during code optimization: %s", sanitized)
        raise RuntimeError(sanitized) from None
    except Exception as exc:
        sanitized = sanitize_error_message(exc, api_key=api_key)
        logger.error("Unexpected error during code optimization: %s", sanitized)
        raise RuntimeError(sanitized) from None

    # 6. Extract response text
    if not response or not response.text:
        raise ValueError(
            "Gemini returned an empty response with no content. Optimization was not applied."
        )

    # 7. Parse and strictly validate the JSON payload
    validated_result = validate_and_parse_response(response.text)

    return validated_result
