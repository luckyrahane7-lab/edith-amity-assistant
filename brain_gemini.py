"""Gemini-backed conversational memory for EDITH's voice assistant."""

import os
import re
import unicodedata
from collections import deque
from datetime import datetime
from pathlib import Path

from google import genai
from google.genai import types


MODEL_NAME = "gemini-3.8-flash"
MAX_EXCHANGES = 5


def _clean_api_key(value: str) -> str:
    """Remove whitespace, quote marks, and invisible formatting characters."""
    quote_marks = {'"', "'", "`"}
    removable_categories = {"Cc", "Cf", "Cs", "Pi", "Pf", "Zl", "Zp", "Zs"}
    return "".join(
        character
        for character in value
        if not character.isspace()
        and character not in quote_marks
        and unicodedata.category(character) not in removable_categories
    )


def _read_api_key() -> tuple[str, str]:
    """Read and sanitize GEMINI_API_KEY without displaying the value."""
    project_dir = Path(__file__).resolve().parent
    checked_paths = [project_dir / ".env", project_dir / ".env.txt"]
    for env_path in checked_paths:
        if not env_path.exists():
            continue
        with env_path.open("r", encoding="utf-8") as env_file:
            for line in env_file:
                stripped = line.strip()
                key_name, separator, raw_value = stripped.partition("=")
                if separator and key_name.strip() == "GEMINI_API_KEY":
                    value = _clean_api_key(raw_value)
                    if value:
                        return value, str(env_path)

    environment_key = _clean_api_key(os.getenv("GEMINI_API_KEY", ""))
    if environment_key:
        return environment_key, "environment variable GEMINI_API_KEY"

    checked_files = "\n".join(
        f"- {path} (exists: {'yes' if path.exists() else 'no'})"
        for path in checked_paths
    )
    raise RuntimeError(
        "GEMINI_API_KEY was not found. Checked these files:\n" + checked_files
    )


def _limit_to_three_sentences(text: str) -> str:
    """Keep Gemini's spoken reply to at most three sentences."""
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return ""
    sentences = re.split(r"(?<=[.!?])\s+", text)
    return " ".join(sentences[:3]).strip()


class GeminiBrain:
    """Answer questions with Gemini and keep the five latest exchanges."""

    def __init__(self) -> None:
        api_key, key_source = _read_api_key()
        print(
            f"Gemini key source: {key_source}; length: {len(api_key)}; "
            f"starts with AIza: {'yes' if api_key.startswith('AIza') else 'no'}",
            flush=True,
        )
        self._client = genai.Client(api_key=api_key)
        self._history: deque[tuple[str, str]] = deque(maxlen=MAX_EXCHANGES)

    def ask(self, question: str) -> str:
        """Return a short answer and remember this successful question/answer."""
        hour = datetime.now().hour
        time_greeting = (
            "Good morning" if hour < 12 else
            "Good afternoon" if hour < 17 else
            "Good evening"
        )
        prior_turns = "\n".join(
            f"User: {old_question}\nEDITH: {old_answer}"
            for old_question, old_answer in self._history
        )
        system_instruction = (
            "You are EDITH, a sharp, warm, confident guy and a good friend to the user. "
            "EDITH is male; use he/him pronouns whenever referring to him. Answer "
            "briefly in no more than three short spoken sentences. Use plain text only: "
            "no markdown, headings, or lists. On the first exchange, begin with the "
            f"time-of-day greeting '{time_greeting}'. Use the conversation history to "
            "understand follow-up questions."
        )
        prompt = (
            "Conversation history:\n"
            f"{prior_turns or '(no earlier exchanges)'}\n\n"
            f"Current question: {question}"
        )
        response = self._client.models.generate_content(
            model=MODEL_NAME,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_instruction,
                max_output_tokens=180,
            ),
        )
        answer = _limit_to_three_sentences(response.text or "")
        if not answer:
            raise RuntimeError("Gemini returned an empty answer.")
        self._history.append((question, answer))
        return answer
