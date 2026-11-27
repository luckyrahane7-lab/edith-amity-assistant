"""Safely compare Gemini API key authentication methods."""

import importlib.metadata
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from google import genai
from google.genai import types

from brain_gemini import MODEL_NAME, _read_api_key


def _one_sentence(text: str) -> str:
    """Keep the displayed success result to one sentence."""
    text = re.sub(r"\s+", " ", text or "").strip()
    match = re.search(r".+?[.!?](?:\s|$)", text)
    return match.group(0).strip() if match else text


def _print_sdk_error(label: str, error: Exception) -> None:
    """Print only safe code and status fields, never the exception message."""
    code = getattr(error, "code", None)
    status = getattr(error, "status", None)
    response = getattr(error, "response", None)
    if status is None and response is not None:
        status = getattr(response, "status_code", None)
    print(f"{label}: error code={code if code is not None else 'unknown'}; "
          f"status={status if status is not None else 'unknown'}")


def _run_sdk(label: str, key: str, *, vertexai: bool = False) -> None:
    try:
        client = genai.Client(api_key=key, vertexai=True) if vertexai else genai.Client(api_key=key)
        response = client.models.generate_content(
            model=MODEL_NAME,
            contents="Say hi",
            config=types.GenerateContentConfig(
                system_instruction="Reply in exactly one short sentence.",
                max_output_tokens=40,
            ),
        )
        print(f"{label}: worked — {_one_sentence(response.text)}")
    except Exception as error:
        _print_sdk_error(label, error)


def _rest_error_fields(error: HTTPError) -> tuple[object, object]:
    """Extract only the API error code and status from a REST error body."""
    try:
        detail = json.loads(error.read().decode("utf-8")).get("error", {})
        return detail.get("code", error.code), detail.get("status", "HTTP_ERROR")
    except Exception:
        return error.code, "HTTP_ERROR"


def _run_rest(key: str) -> None:
    label = "C"
    endpoint = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{quote(MODEL_NAME, safe='')}:generateContent"
    )
    body = json.dumps({
        "contents": [{"parts": [{"text": "Say hi"}]}],
        "generationConfig": {"maxOutputTokens": 40},
    }).encode("utf-8")
    request = Request(
        endpoint,
        data=body,
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
        method="POST",
    )
    try:
        with urlopen(request, timeout=45) as response:
            data = json.loads(response.read().decode("utf-8"))
        reply = " ".join(
            part.get("text", "")
            for part in data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        )
        print(f"{label}: worked — {_one_sentence(reply)}")
    except HTTPError as error:
        code, status = _rest_error_fields(error)
        print(f"{label}: error code={code}; status={status}")
    except URLError:
        print(f"{label}: error code=unavailable; status=network error")
    except Exception:
        print(f"{label}: error code=unknown; status=unknown")


def main() -> None:
    print(f"google-genai version: {importlib.metadata.version('google-genai')}")
    key, _source = _read_api_key()
    _run_sdk("A", key)
    _run_sdk("B", key, vertexai=True)
    _run_rest(key)


if __name__ == "__main__":
    main()
