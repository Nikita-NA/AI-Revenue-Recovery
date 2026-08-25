"""Shared Gemini client with retry logic for free-tier rate limits."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()

GEMINI_MODEL = "gemini-3.1-flash-lite"
MAX_RETRIES = 4
BASE_DELAY = 2.0  # seconds — used only when retryDelay is absent

_client: genai.Client | None = None
_gemini_call_count = 0


def reset_call_count() -> None:
    global _gemini_call_count
    _gemini_call_count = 0


def get_call_count() -> int:
    return _gemini_call_count

# e.g. "52s", "1.5s", "2.00s"
_RETRY_DELAY_RE = re.compile(
    r"""retryDelay['":\s]+['"]?(\d+(?:\.\d+)?)s""",
    re.IGNORECASE,
)
_RETRY_SECONDS_RE = re.compile(
    r"""retry_delay.*?seconds['":\s]+(\d+(?:\.\d+)?)""",
    re.IGNORECASE | re.DOTALL,
)


def _get_client() -> genai.Client:
    global _client
    if _client is not None:
        return _client

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY not set. Copy .env.example to .env and add your key.")

    _client = genai.Client(api_key=api_key)
    return _client


def _is_retryable(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    if code in (429, 503):
        return True
    err = str(exc).lower()
    return (
        "429" in err
        or "503" in err
        or "rate" in err
        or "quota" in err
        or "resource_exhausted" in err
        or "unavailable" in err
        or "overloaded" in err
        or "try again later" in err
    )


def _parse_duration_seconds(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        if "seconds" in value:
            nanos = float(value.get("nanos") or 0) / 1_000_000_000
            return float(value["seconds"]) + nanos
        return None
    text = str(value).strip().strip("'\"")
    match = re.fullmatch(r"(\d+(?:\.\d+)?)s?", text, re.IGNORECASE)
    if match:
        return float(match.group(1))
    return None


def _walk_retry_delay(obj: Any) -> float | None:
    """Find google.rpc.RetryInfo.retryDelay anywhere in a nested error payload."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in ("retryDelay", "retry_delay"):
                parsed = _parse_duration_seconds(value)
                if parsed is not None:
                    return parsed
            nested = _walk_retry_delay(value)
            if nested is not None:
                return nested
    elif isinstance(obj, list):
        for item in obj:
            nested = _walk_retry_delay(item)
            if nested is not None:
                return nested
    return None


def parse_retry_delay_seconds(exc: Exception) -> float | None:
    """
    Extract RetryInfo.retryDelay from a 429 RESOURCE_EXHAUSTED error.
    Returns seconds, or None if the field is not present.
    """
    details = getattr(exc, "details", None)
    if details is not None:
        found = _walk_retry_delay(details)
        if found is not None:
            return found

    blob = str(exc)
    match = _RETRY_DELAY_RE.search(blob) or _RETRY_SECONDS_RE.search(blob)
    if match:
        return float(match.group(1))
    return None


def _backoff_seconds(exc: Exception, attempt: int) -> float:
    suggested = parse_retry_delay_seconds(exc)
    if suggested is not None and suggested > 0:
        # Small buffer so we don't immediately re-hit the quota window.
        return suggested + 0.5
    return BASE_DELAY * (2 ** attempt)


def call_gemini(
    system_prompt: str,
    user_prompt: str,
    response_schema: dict,
) -> dict:
    """
    Call Gemini with JSON schema enforcement.
    On 429 RESOURCE_EXHAUSTED, sleeps for the API's retryDelay when present;
    otherwise uses exponential backoff. 503/overloaded is also retryable.
    """
    client = _get_client()
    config = types.GenerateContentConfig(
        system_instruction=system_prompt,
        temperature=0.3,
        response_mime_type="application/json",
        # Dict JSON Schema (not a Pydantic model) uses response_json_schema
        # in google-genai; response_schema is for Pydantic / types.Schema.
        response_json_schema=response_schema,
    )

    last_error: Exception | None = None
    for attempt in range(MAX_RETRIES):
        try:
            global _gemini_call_count
            _gemini_call_count += 1
            response = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=user_prompt,
                config=config,
            )
            text = (response.text or "").strip()
            return json.loads(text)
        except json.JSONDecodeError:
            raise
        except Exception as exc:
            last_error = exc
            if _is_retryable(exc):
                delay = _backoff_seconds(exc, attempt)
                print(
                    f"  [Gemini] Transient error ({exc}), "
                    f"waiting {delay:.0f}s (attempt {attempt + 1}/{MAX_RETRIES})"
                )
                time.sleep(delay)
            else:
                raise

    raise RuntimeError(f"Gemini call failed after {MAX_RETRIES} retries: {last_error}")
