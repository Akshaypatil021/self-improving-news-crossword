"""Gemini LLM client with SDK + stdlib REST fallback and explicit dry-run mock support.

Environment variables (loaded from process env or local .env file):
  - GEMINI_API_KEY: Required for live Gemini API calls (never hardcoded or logged).
  - GEMINI_MODEL:   Optional model name (default: "gemini-2.5-flash").
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

DEFAULT_MODEL = "gemini-2.5-flash"
_ENV_LOADED = False


def _load_dotenv(env_path: str | Path = ".env") -> None:
    """Populate os.environ from a local .env file without overriding existing vars."""
    global _ENV_LOADED
    if _ENV_LOADED:
        return
    _ENV_LOADED = True

    path = Path(env_path)
    if not path.is_file():
        # Also check next to this module.
        alt = Path(__file__).resolve().parent / ".env"
        if alt.is_file():
            path = alt
        else:
            return

    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv(dotenv_path=path, override=False)
        return
    except ImportError:
        pass

    try:
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            if "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]
            if key and key not in os.environ:
                os.environ[key] = val
    except OSError:
        pass


def get_api_key() -> str:
    """Return GEMINI_API_KEY from environment/.env (empty string if unset)."""
    _load_dotenv()
    return os.environ.get("GEMINI_API_KEY", "").strip()


def get_model() -> str:
    """Return configured GEMINI_MODEL or the default model."""
    _load_dotenv()
    model = os.environ.get("GEMINI_MODEL", "").strip()
    return model or DEFAULT_MODEL


def is_configured() -> bool:
    """Return True if a non-empty GEMINI_API_KEY is available."""
    return bool(get_api_key())


def _extract_json(text: str) -> dict[str, Any] | list[Any]:
    """Parse JSON from a model response, tolerating markdown code fences or prose."""
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("Model returned empty response.")

    # Direct parse first.
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, (dict, list)):
            return parsed
    except json.JSONDecodeError:
        pass

    # Fenced code block extraction.
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, re.IGNORECASE)
    if fence_match:
        inner = fence_match.group(1).strip()
        try:
            parsed = json.loads(inner)
            if isinstance(parsed, (dict, list)):
                return parsed
        except json.JSONDecodeError:
            cleaned = inner

    # Fallback: locate outermost JSON object or array.
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start = cleaned.find(open_ch)
        end = cleaned.rfind(close_ch)
        if start != -1 and end != -1 and end > start:
            snippet = cleaned[start : end + 1]
            try:
                parsed = json.loads(snippet)
                if isinstance(parsed, (dict, list)):
                    return parsed
            except json.JSONDecodeError:
                continue

    raise ValueError("Could not parse valid JSON from model response.")


def _redact_secret(message: str, api_key: str) -> str:
    """Ensure api_key never leaks into exception messages."""
    if api_key and api_key in message:
        return message.replace(api_key, "[REDACTED]")
    return message


def _call_via_sdk(
    prompt: str,
    system_prompt: str,
    temperature: float,
    model: str,
    api_key: str,
) -> str:
    """Call Gemini using google-genai SDK if installed."""
    from google import genai  # type: ignore
    from google.genai import types  # type: ignore

    client = genai.Client(api_key=api_key)
    cfg_kwargs: dict[str, Any] = {
        "temperature": temperature,
        "response_mime_type": "application/json",
    }
    if system_prompt:
        cfg_kwargs["system_instruction"] = system_prompt

    config = types.GenerateContentConfig(**cfg_kwargs)
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=config,
    )
    return (response.text or "").strip()


def _call_via_rest(
    prompt: str,
    system_prompt: str,
    temperature: float,
    model: str,
    api_key: str,
    timeout_sec: int = 90,
) -> str:
    """Call Gemini REST endpoint using Python stdlib only."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload: dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": temperature,
            "responseMimeType": "application/json",
        },
    }
    if system_prompt:
        payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:400]
        except OSError:
            pass
        raise RuntimeError(
            _redact_secret(f"Gemini HTTP {exc.code}: {detail}", api_key)
        ) from None
    except urllib.error.URLError as exc:
        raise RuntimeError(
            _redact_secret(f"Gemini network error: {exc.reason}", api_key)
        ) from None

    parsed = json.loads(body)
    candidates = parsed.get("candidates") or []
    if not candidates:
        feedback = parsed.get("promptFeedback", {})
        raise RuntimeError(f"Gemini returned no candidates (feedback={feedback}).")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
    return text.strip()


def generate_json(
    prompt: str,
    system_prompt: str = "",
    temperature: float = 0.4,
    mock_fn: Callable[[], dict[str, Any] | list[Any]] | None = None,
    use_mock: bool = False,
    max_retries: int = 5,
) -> dict[str, Any] | list[Any]:
    """Generate a structured JSON response from Gemini (or mock_fn in dry-run mode).

    Args:
        prompt: User prompt text.
        system_prompt: Optional system instruction.
        temperature: Sampling temperature.
        mock_fn: Optional zero-arg callable returning a dict/list when use_mock=True.
        use_mock: If True (or env LLM_DRY_RUN=1), invokes mock_fn instead of network API.
        max_retries: Retry attempts for transient API, rate-limit (429), or JSON-parse failures.
    """
    env_dry = os.environ.get("LLM_DRY_RUN", "").strip().lower() in ("1", "true", "yes")
    if use_mock or env_dry:
        if mock_fn is None:
            raise ValueError("use_mock=True requires a mock_fn callback.")
        result = mock_fn()
        if not isinstance(result, (dict, list)):
            raise TypeError(f"mock_fn must return dict or list, got {type(result).__name__}")
        return result

    api_key = get_api_key()
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY is not set. Add it to your environment or .env file, "
            "or run with --dry-run for offline testing."
        )

    model = get_model()
    use_sdk = False
    try:
        import google.genai  # noqa: F401  # type: ignore

        use_sdk = True
    except ImportError:
        use_sdk = False

    # Gentle pacing between live Gemini calls to stay under free-tier RPM limits.
    try:
        min_delay = float(os.environ.get("GEMINI_MIN_DELAY", "2.0"))
    except ValueError:
        min_delay = 2.0
    if min_delay > 0:
        time.sleep(min_delay)

    last_error: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            if use_sdk:
                raw_text = _call_via_sdk(prompt, system_prompt, temperature, model, api_key)
            else:
                raw_text = _call_via_rest(prompt, system_prompt, temperature, model, api_key)
            return _extract_json(raw_text)
        except Exception as exc:  # noqa: BLE001
            safe_msg = _redact_secret(str(exc), api_key)
            last_error = RuntimeError(safe_msg)
            # Fail fast on non-transient auth errors.
            if any(code in safe_msg for code in ("HTTP 401", "HTTP 403", "API_KEY_INVALID")):
                raise last_error from None
            if attempt < max_retries:
                is_rate_limit = "429" in safe_msg or "RESOURCE_EXHAUSTED" in safe_msg
                if is_rate_limit:
                    match = re.search(r"retry in (\d+(?:\.\d+)?)s", safe_msg, re.IGNORECASE)
                    wait_sec = float(match.group(1)) + 2.0 if match else min(20.0 * attempt, 65.0)
                    print(
                        f"  [llm_client] Rate limited (429), waiting {wait_sec:.0f}s "
                        f"before retry {attempt}/{max_retries - 1}..."
                    )
                    time.sleep(wait_sec)
                else:
                    time.sleep(min(2 ** attempt, 8))

    assert last_error is not None
    raise last_error
