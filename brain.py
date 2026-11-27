"""Groq-backed conversational memory for EDITH's voice assistant."""

import os
import json
import re
import unicodedata
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Iterator

from groq import Groq


MODEL_PREFERENCE = (
    "openai/gpt-oss-20b",
    "llama-3.1-8b-instant",
    "llama-3.3-70b-versatile",
)
MAX_EXCHANGES = 5
GROQ_TIMEOUT_SECONDS = 10.0


def _clean_api_key(value: str) -> str:
    """Remove spaces, quotes, and invisible formatting characters."""
    quote_marks = {'"', "'", "`"}
    removable_categories = {"Cc", "Cf", "Cs", "Pi", "Pf", "Zl", "Zp", "Zs"}
    return "".join(
        character
        for character in value
        if not character.isspace()
        and character not in quote_marks
        and unicodedata.category(character) not in removable_categories
    )


def read_groq_api_key() -> str:
    """Read GROQ_API_KEY from .env or .env.txt without showing its value."""
    project_dir = Path(__file__).resolve().parent
    checked_paths = [project_dir / ".env", project_dir / ".env.txt"]
    for env_path in checked_paths:
        if not env_path.exists():
            continue
        with env_path.open("r", encoding="utf-8") as env_file:
            for line in env_file:
                name, separator, raw_value = line.strip().partition("=")
                if separator and name.strip() == "GROQ_API_KEY":
                    key = _clean_api_key(raw_value)
                    if key:
                        return key

    environment_key = _clean_api_key(os.getenv("GROQ_API_KEY", ""))
    if environment_key:
        return environment_key

    checked_files = "\n".join(
        f"- {path} (exists: {'yes' if path.exists() else 'no'})"
        for path in checked_paths
    )
    raise RuntimeError("GROQ_API_KEY was not found. Checked these files:\n" + checked_files)


def read_user_name() -> str:
    """Read a display name from USER_NAME or the project .env file."""
    value = os.getenv("USER_NAME", "").strip()
    if not value:
        env_path = Path(__file__).resolve().parent / ".env"
        if env_path.is_file():
            with env_path.open("r", encoding="utf-8") as env_file:
                for line in env_file:
                    name, separator, raw_value = line.strip().partition("=")
                    if separator and name.strip() == "USER_NAME":
                        value = raw_value.strip()
                        break

    value = value.strip().strip("\\\"'`").strip()
    value = " ".join(value.split())[:40]
    if not value or not all(
        unicodedata.category(character)[0] in {"L", "M"} or character in " '-"
        for character in value
    ):
        return "friend"
    return value


def _limit_to_sentences(text: str, limit: int) -> str:
    """Keep EDITH's spoken reply within the requested sentence limit."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return ""
    return " ".join(re.split(r"(?<=[.!?])\s+", text)[:limit]).strip()


class GroqBrain:
    """Answer questions with Groq and remember the five latest exchanges."""

    def __init__(self) -> None:
        self._client = Groq(
            api_key=read_groq_api_key(),
            timeout=GROQ_TIMEOUT_SECONDS,
            max_retries=0,
        )
        self._history: deque[tuple[str, str]] = deque(maxlen=MAX_EXCHANGES)
        self._model = self._choose_model()
        print(f"Using Groq model: {self._model}", flush=True)

    def _choose_model(self) -> str:
        """Query Groq's current model list and select a preferred fast chat model."""
        model_list = self._client.models.list()
        active_models = {
            model.id
            for model in model_list.data
            if getattr(model, "active", True)
        }
        for model_name in MODEL_PREFERENCE:
            if model_name in active_models:
                return model_name
        raise RuntimeError("No preferred fast chat model is active for this Groq account.")

    def stream_answer(self, question: str, attendance_context: dict | None = None) -> Iterator[str]:
        """Stream a spoken answer grounded in the latest Python-computed snapshot."""
        asks_for_full_attendance = bool(
            re.search(r"\b(full|everything|each subject|every subject|all subjects|read everything)\b", question, re.I)
        )
        attendance_question = bool(
            re.search(r"\b(attendance|attend|absent|class|classes|subject|subjects|skip|weakest|percentage)\b", question, re.I)
        ) or asks_for_full_attendance
        asks_for_detail = bool(re.search(r"\b(detail|detailed|elaborate|in depth|step by step|more detail|explain fully)\b", question, re.I))
        raw_snapshot = (attendance_context or {}).get("snapshot")
        subject_count = int((raw_snapshot or {}).get("totals", {}).get("subjects", 0))
        sentence_limit = (
            max(8, subject_count + 8)
            if attendance_question and asks_for_full_attendance
            else max(8, subject_count + 5)
            if attendance_question
            else 5
            if asks_for_detail
            else 2
        )
        user_name = read_user_name()
        hour = datetime.now().hour
        time_greeting = (
            f"Good morning, {user_name}" if hour < 12 else
            f"Good afternoon, {user_name}" if hour < 17 else
            f"Good evening, {user_name}"
        )
        compact_snapshot = None
        if attendance_context is not None:
            source_snapshot = attendance_context.get("snapshot")
            compact_snapshot = {
                "snapshot": None if source_snapshot is None else {
                    "totals": source_snapshot.get("totals", {}),
                    "group_counts": source_snapshot.get("group_counts", {}),
                    "groups": source_snapshot.get("groups", {}),
                    "weakest_subject": source_snapshot.get("weakest_subject"),
                },
                "age_minutes": attendance_context.get("age_minutes"),
                "refresh_error": attendance_context.get("refresh_error"),
            }
        snapshot_json = json.dumps(compact_snapshot, ensure_ascii=False, separators=(",", ":"))

        system_instruction = (
            f"You are EDITH, a sharp, warm, confident guy and a good friend to {user_name}. "
            "EDITH is male; use he/him pronouns whenever referring to himself. Speak "
            "like a sharp, warm friend. Use plain spoken words only, with no symbols, "
            "tables, markdown, headings, or lists. The attendance JSON below contains "
            "values fully computed by Python, including percentage_rounded and "
            "overall_rounded for speech. Never do arithmetic, round a number, or derive "
            "a missing value. Only quote supplied values and groups. If refresh_error is present, "
            "be clear the snapshot could not be refreshed and may be old; never call it "
            "current. For attendance answers, start with the subject count, attended "
            "classes out of total classes, absent classes, and overall_rounded. Then say each Danger subject's name, "
            "percentage_rounded, absent count, and classes_needed_to_reach_75. Then give each "
            "Good subject's attended, absent, and total counts plus percentage_rounded. "
            "Name Excellent subjects in one casual "
            "sentence, and mention the In between count. End a short attendance summary "
            f"by asking if {user_name} wants every subject's numbers. If {user_name} asks full, "
            "everything, or each subject, read all subjects with attended out of total "
            "and percentage_rounded, grouped by section; for Danger also say classes needed, and "
            "for skip questions use the matching subject's classes_i_can_still_miss_and_stay_at_75 exactly; "
            "if it is zero, say no extra misses are safe, and never calculate tomorrow's class count. "
            "For weakest-subject questions use snapshot.weakest_subject from the JSON. "
            "If snapshot is null, say the attendance data is unavailable and answer any "
            "general part normally. For non-attendance questions, answer in up to two "
            f"short spoken sentences unless {user_name} asks for more detail. Use recent "
            "conversation for follow-ups. On the first general exchange only, begin "
            "with the time-of-day greeting "
            f"'{time_greeting}'.\nCompact attendance context JSON: {snapshot_json}"
        )
        messages = [{"role": "system", "content": system_instruction}]
        for old_question, old_answer in self._history:
            messages.append({"role": "user", "content": old_question})
            messages.append({"role": "assistant", "content": old_answer})
        messages.append({"role": "user", "content": question})

        request_options = {}
        if self._model.startswith("openai/gpt-oss-"):
            request_options = {"reasoning_effort": "low", "include_reasoning": False}

        if attendance_question:
            max_tokens = min(1400, 200 + 70 * subject_count)
        else:
            max_tokens = 400 if asks_for_detail else 200

        stream = self._client.chat.completions.create(
            model=self._model,
            messages=messages,
            max_tokens=max_tokens,
            temperature=0.7,
            stream=True,
            **request_options,
        )
        pending = ""
        speech_chunks: list[str] = []
        completed_sentences = 0
        emitted_first_chunk = False
        try:
            for chunk in stream:
                piece = chunk.choices[0].delta.content or ""
                pending += piece
                while completed_sentences < sentence_limit:
                    boundary = None
                    for candidate in re.finditer(r"[,.!?](?=\s)", pending):
                        candidate_text = pending[:candidate.end()]
                        word_count = len(re.findall(r"\b[\w']+\b", candidate_text))
                        is_sentence_end = candidate.group(0) in {".", "!", "?"}
                        if not emitted_first_chunk and word_count >= 5:
                            boundary = candidate
                            break
                        if emitted_first_chunk and is_sentence_end:
                            boundary = candidate
                            break
                    if boundary is None:
                        break
                    chunk_text = pending[:boundary.end()].strip()
                    pending = pending[boundary.end():].lstrip()
                    if not chunk_text:
                        continue
                    speech_chunks.append(chunk_text)
                    emitted_first_chunk = True
                    if chunk_text[-1] in {".", "!", "?"}:
                        completed_sentences += 1
                    yield chunk_text
            if pending.strip() and completed_sentences < sentence_limit:
                speech_chunks.append(pending.strip())
                yield pending.strip()
        finally:
            stream.close()

        answer = _limit_to_sentences(" ".join(speech_chunks), sentence_limit)
        if not answer:
            raise RuntimeError("Groq returned an empty answer.")
        self._history.append((question, answer))

    def ask(self, question: str, attendance_context: dict | None = None) -> str:
        """Return the same short answer without streaming for other callers."""
        return " ".join(self.stream_answer(question, attendance_context))
