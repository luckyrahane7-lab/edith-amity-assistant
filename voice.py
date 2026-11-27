"""Voice loop for EDITH with continuous conversation and streaming replies."""

import asyncio
from copy import deepcopy
import hashlib
import queue
import re
import tempfile
import threading
import time
import wave
from collections import deque
from difflib import SequenceMatcher
from pathlib import Path

import edge_tts
from groq import Groq
import numpy as np
import pygame
import sounddevice as sd

from brain import GroqBrain, read_groq_api_key
from dashboard import EdithDashboard
from edith_log import log_exception
from main import get_attendance, get_attendance_snapshot


VOICE_NAME = "en-US-AndrewNeural"
SAMPLE_RATE = 16_000
CHANNELS = 1
BLOCK_SECONDS = 0.1
BLOCK_SIZE = int(SAMPLE_RATE * BLOCK_SECONDS)
VOICE_THRESHOLD = 100
END_OF_SPEECH_PAUSE = 0.7
MAX_UTTERANCE_SECONDS = 15
MIN_UTTERANCE_SECONDS = 0.4
CONVERSATION_SILENCE_SECONDS = 60
AFTER_SPEECH_IGNORE_SECONDS = 0.7
WHISPER_MODEL = "whisper-large-v3-turbo"
TRANSCRIPTION_PROMPT = "EDITH, Amizone, attendance"
WAKE_PHRASE = "Wake up E.D.I.T.H"
WAKE_WORDS = ("edith", "edit", "idiot", "eddie", "adith", "88", "it", "at", "ed")
WAKE_COOLDOWN_SECONDS = 3
FILLER_DELAY_SECONDS = 1.5

ignore_listening_until = 0.0
dashboard: EdithDashboard | None = None
transcription_client: Groq | None = None
last_edith_spoken = ""
current_status: str | None = None
TTS_NETWORK_TIMEOUT_SECONDS = 15
GROQ_TIMEOUT_SECONDS = 10
SPEECH_TIMEOUT_MESSAGE = "Sorry, that took too long"
ATTENDANCE_CACHE_SECONDS = 5 * 60
attendance_cache: dict | None = None
attendance_cache_updated_at: float | None = None
attendance_lock = threading.Lock()
attendance_refresh_signal: threading.Event | None = None
attendance_refreshing = False
attendance_refresh_error: str | None = None
last_turn_timing: dict = {}
last_speech_timing: dict = {}
SPEECH_CACHE_DIR = Path(__file__).resolve().parent / ".edith_audio_cache"
FIXED_SPEECH = (
    "Yes, I’m listening.",
    "One sec.",
    "Going to sleep",
    "Sorry, that took too long",
    "I’ll be here when you need me. Goodbye.",
    "Sorry, I couldn’t get an answer right now.",
    "I couldn’t read attendance right now.",
    "I can’t reach Amizone. Please log in in the Chrome window I opened.",
)


def set_status(status: str) -> None:
    """Update local and dashboard state, printing only actual state changes."""
    global current_status
    normalized = status.strip().lower()
    display = normalized.title()
    if current_status != display:
        current_status = display
        print(f"STATUS: {display}", flush=True)
    if dashboard is not None:
        try:
            dashboard.set_state(normalized)
        except Exception as error:
            log_exception("dashboard status update", error)
            if current_status != "Listening":
                current_status = "Listening"
                print("STATUS: Listening", flush=True)


def dashboard_update(stage: str, method: str, *args) -> None:
    """Apply a dashboard update without allowing it to stop the voice loop."""
    if dashboard is None:
        return
    try:
        getattr(dashboard, method)(*args)
    except Exception as error:
        log_exception(stage, error)
        set_status("Listening")


def is_timeout_error(error: BaseException) -> bool:
    """Recognize built-in and SDK timeout exception types by class name."""
    return isinstance(error, TimeoutError) or "timeout" in type(error).__name__.lower()


def _speech_cache_path(text: str) -> Path:
    cache_key = hashlib.sha256(f"{VOICE_NAME}\0{text}".encode("utf-8")).hexdigest()
    return SPEECH_CACHE_DIR / f"{cache_key}.mp3"


async def _warm_one_phrase(text: str) -> None:
    path = _speech_cache_path(text)
    if path.is_file():
        return
    try:
        await asyncio.wait_for(
            edge_tts.Communicate(text, VOICE_NAME).save(str(path)),
            timeout=TTS_NETWORK_TIMEOUT_SECONDS,
        )
    except Exception as error:
        log_exception("fixed phrase audio cache", error)


def warm_speech_cache() -> None:
    """Pre-generate common short replies so wake and control phrases play fast."""
    SPEECH_CACHE_DIR.mkdir(parents=True, exist_ok=True)

    async def warm_all() -> None:
        await asyncio.gather(*(_warm_one_phrase(text) for text in FIXED_SPEECH))

    started = time.monotonic()
    asyncio.run(warm_all())
    cached = sum(_speech_cache_path(text).is_file() for text in FIXED_SPEECH)
    print(f"Speech phrase cache ready: {cached}/{len(FIXED_SPEECH)} in {time.monotonic() - started:.2f}s.", flush=True)


def _is_attendance_question(question: str) -> bool:
    """Decide when the attendance cache must be refreshed before answering."""
    return bool(re.search(
        r"\b(attendance|attend|absent|class|classes|subject|subjects|skip|weakest|percentage|miss|full|everything)\b|each subject|all subjects",
        question,
        re.I,
    ))


def _attendance_context_for_question(question: str) -> dict:
    """Return the latest cache immediately and request background refresh if stale."""
    with attendance_lock:
        cached_snapshot = deepcopy(attendance_cache)
        refreshed_at = attendance_cache_updated_at
        refresh_error = attendance_refresh_error
        refreshing = attendance_refreshing
    age = time.monotonic() - refreshed_at if refreshed_at is not None else None
    if (age is None or age >= ATTENDANCE_CACHE_SECONDS or _is_attendance_question(question)) and attendance_refresh_signal is not None:
        attendance_refresh_signal.set()
    age_minutes = round(age / 60, 1) if age is not None else None
    if cached_snapshot is None and refreshing and not refresh_error:
        refresh_error = "The first attendance refresh is still running."
    return {"snapshot": cached_snapshot, "age_minutes": age_minutes, "refresh_error": refresh_error}


def _refresh_attendance_snapshot() -> None:
    """Update attendance in the background, retaining the last good cache on failure."""
    global attendance_cache, attendance_cache_updated_at, attendance_refreshing, attendance_refresh_error
    started = time.monotonic()
    with attendance_lock:
        attendance_refreshing = True
    try:
        result = get_attendance()
        fresh = get_attendance_snapshot()
        if fresh is None:
            raise RuntimeError(result)
        with attendance_lock:
            attendance_cache = fresh
            attendance_cache_updated_at = time.monotonic()
            attendance_refresh_error = None
        dashboard_update("dashboard attendance update", "update_attendance", fresh)
    except Exception as error:
        log_exception("background attendance refresh", error)
        with attendance_lock:
            attendance_refresh_error = _safe_groq_error(error)
        dashboard_update(
            "dashboard attendance refresh note",
            "add_transcript",
            "EDITH",
            f"Attendance refresh failed; keeping the cached snapshot: {_safe_groq_error(error)}",
        )
    finally:
        with attendance_lock:
            attendance_refreshing = False
        print(f"Thinking took {time.monotonic() - started:.2f}s for background attendance refresh.", flush=True)


def _start_attendance_refresher() -> tuple[threading.Event, threading.Event, threading.Thread]:
    """Refresh immediately, then every five minutes while EDITH is awake."""
    stop_event = threading.Event()
    refresh_signal = threading.Event()
    refresh_signal.set()
    thread = threading.Thread(
        target=_attendance_refresh_loop,
        args=(stop_event, refresh_signal),
        name="edith-attendance-refresh",
        daemon=True,
    )
    thread.start()
    return stop_event, refresh_signal, thread


def _attendance_refresh_loop(stop_event: threading.Event, refresh_signal: threading.Event) -> None:
    global attendance_refresh_signal
    attendance_refresh_signal = refresh_signal
    while not stop_event.is_set():
        if not refresh_signal.wait(timeout=ATTENDANCE_CACHE_SECONDS):
            refresh_signal.set()
        if stop_event.is_set():
            break
        refresh_signal.clear()
        _refresh_attendance_snapshot()


def calibrate_microphone() -> None:
    """Measure one second of room noise and set a speech threshold above it."""
    global VOICE_THRESHOLD
    started = time.monotonic()
    noise_levels: list[float] = []
    with sd.InputStream(
        samplerate=SAMPLE_RATE,
        channels=CHANNELS,
        dtype="int16",
        blocksize=BLOCK_SIZE,
    ) as microphone:
        for _ in range(round(1 / BLOCK_SECONDS)):
            audio_block, _overflowed = microphone.read(BLOCK_SIZE)
            noise_levels.append(float(np.sqrt(np.mean(np.square(audio_block.astype(np.float32))))))
    background_rms = float(np.percentile(noise_levels, 75)) if noise_levels else 0.0
    VOICE_THRESHOLD = max(75.0, background_rms * 1.7)
    print(
        f"Noise calibration took {time.monotonic() - started:.2f}s; "
        f"speech threshold set to {VOICE_THRESHOLD:.0f}.",
        flush=True,
    )


def speak(text: str, return_to: str | None = None) -> None:
    """Speak with Edge TTS; microphone listening is paused until playback ends."""
    global ignore_listening_until, last_edith_spoken, last_speech_timing
    started = time.monotonic()
    last_edith_spoken = text
    audio_path = _speech_cache_path(text)
    cached = audio_path.is_file()
    temporary_audio = not cached
    timed_out = False
    tts_started = time.monotonic()
    set_status("Speaking")
    try:
        if temporary_audio:
            with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as audio_file:
                audio_path = Path(audio_file.name)
            asyncio.run(asyncio.wait_for(
                edge_tts.Communicate(text, VOICE_NAME).save(str(audio_path)),
                timeout=TTS_NETWORK_TIMEOUT_SECONDS,
            ))
        tts_finished = time.monotonic()
        playback_started = _play_audio_file(text, audio_path)
        last_speech_timing = {
            "tts_started": tts_started,
            "tts_finished": tts_finished,
            "playback_started": playback_started,
        }
    except Exception as error:
        log_exception("speaking", error)
        timed_out = is_timeout_error(error)
    finally:
        try:
            pygame.mixer.music.stop()
            pygame.mixer.music.unload()
        except Exception as error:
            log_exception("speech playback cleanup", error)
        try:
            if temporary_audio:
                audio_path.unlink(missing_ok=True)
        except OSError as error:
            log_exception("speech audio cleanup", error)
        ignore_listening_until = time.monotonic() + AFTER_SPEECH_IGNORE_SECONDS
        print(f"Speaking took {time.monotonic() - started:.2f}s.", flush=True)
    if timed_out and text != SPEECH_TIMEOUT_MESSAGE:
        set_status("Listening")
        speak(SPEECH_TIMEOUT_MESSAGE, return_to=return_to)
        return
    set_status(return_to or "Listening")


def _play_audio_file(text: str, audio_path: Path) -> float:
    """Play a finished audio file and return the time playback was started."""
    global last_edith_spoken
    last_edith_spoken = text
    set_status("Speaking")
    dashboard_update("dashboard transcript update", "add_transcript", "EDITH", text)
    set_status("Speaking")
    pygame.mixer.music.load(str(audio_path))
    pygame.mixer.music.play()
    playback_started = time.monotonic()
    while pygame.mixer.music.get_busy():
        time.sleep(0.02)
    return playback_started


def listen_for_text(
    timeout_seconds: float | None = None,
    dashboard_state: str = "listening",
) -> str | None:
    """Capture real speech, stop after silence, and transcribe through Groq Whisper."""
    global last_turn_timing
    listening_started = time.monotonic()
    set_status(dashboard_state)
    captured = bytearray()
    speech_started = False
    speech_started_at: float | None = None
    speech_ended_at: float | None = None
    quiet_seconds = 0.0
    result: str | None = ""

    try:
        # The input stream is created only after playback and the echo guard end.
        pause = ignore_listening_until - time.monotonic()
        if pause > 0:
            time.sleep(pause)
        capture_started = time.monotonic()

        with sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=CHANNELS,
            dtype="int16",
            blocksize=BLOCK_SIZE,
        ) as microphone:
            while True:
                if (
                    not speech_started
                    and timeout_seconds is not None
                    and time.monotonic() - listening_started >= timeout_seconds
                ):
                    result = None
                    return result

                audio_block, _overflowed = microphone.read(BLOCK_SIZE)
                block_rms = float(np.sqrt(np.mean(np.square(audio_block.astype(np.float32)))))
                block_has_voice = block_rms >= VOICE_THRESHOLD

                if block_has_voice:
                    if not speech_started:
                        speech_started_at = time.monotonic()
                    speech_started = True
                    quiet_seconds = 0.0
                    speech_ended_at = None
                    captured.extend(audio_block.tobytes())
                elif speech_started:
                    if quiet_seconds == 0.0:
                        speech_ended_at = time.monotonic() - BLOCK_SECONDS
                    captured.extend(audio_block.tobytes())
                    quiet_seconds += BLOCK_SECONDS
                    if quiet_seconds >= END_OF_SPEECH_PAUSE:
                        break

                if speech_started and time.monotonic() - speech_started_at >= MAX_UTTERANCE_SECONDS:
                    break

        finished_at = speech_ended_at or time.monotonic()
        capture_finished_at = time.monotonic()
        spoken_seconds = max(0.0, finished_at - (speech_started_at or finished_at))
        print(f"Listening took {capture_finished_at - capture_started:.2f}s.", flush=True)
        if spoken_seconds < MIN_UTTERANCE_SECONDS:
            print(f"Ignored short audio clip ({spoken_seconds:.2f}s).", flush=True)
            return ""

        set_status("Transcribing")
        transcription_started = time.monotonic()
        last_turn_timing = {
            "end_of_speech": finished_at,
            "transcribe_started": transcription_started,
            "transcribe_finished": None,
            "transcribe_seconds": 0.0,
        }
        language = None
        try:
            result, language = _transcribe_wav(bytes(captured))
            result = result.strip()
        except Exception as error:
            log_exception("transcribing", error)
            if is_timeout_error(error):
                speak(SPEECH_TIMEOUT_MESSAGE, return_to="listening")
            result = ""
        print(f"Transcribing took {time.monotonic() - transcription_started:.2f}s.", flush=True)
        last_turn_timing["transcribe_finished"] = time.monotonic()
        last_turn_timing["transcribe_seconds"] = last_turn_timing["transcribe_finished"] - transcription_started
        if _is_junk_transcript(result, language):
            if result:
                print("Ignored empty, non-English, or low-confidence transcript.", flush=True)
            set_status("Listening")
            return ""
        if _matches_edith_speech(result):
            print("Ignored transcript matching EDITH’s recent speech.", flush=True)
            set_status("Listening")
            return ""
        print(f"Heard: {result}", flush=True)
        if dashboard_state == "listening":
            dashboard_update("dashboard transcript update", "add_transcript", "You", result)
        set_status("Listening")
    except Exception as error:
        log_exception("listening or transcribing", error)
        set_status("Listening")
        if is_timeout_error(error):
            speak(SPEECH_TIMEOUT_MESSAGE, return_to="listening")
        result = ""
    finally:
        if speech_started_at is not None:
            finished_at = speech_ended_at or time.monotonic()
            print(f"You spoke for {max(0.0, finished_at - speech_started_at):.2f}s.", flush=True)
        elif result is None:
            print(f"Listening took {time.monotonic() - listening_started:.2f}s.", flush=True)
    return result


def _transcribe_wav(pcm_audio: bytes) -> tuple[str, str | None]:
    """Send a short WAV clip to Groq's fastest Whisper model."""
    if transcription_client is None:
        raise RuntimeError("Speech transcription is not initialized.")
    audio_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as audio_file:
            audio_path = Path(audio_file.name)
        pcm_audio = _trim_silence(pcm_audio)
        with wave.open(str(audio_path), "wb") as wav_file:
            wav_file.setnchannels(CHANNELS)
            wav_file.setsampwidth(2)
            wav_file.setframerate(SAMPLE_RATE)
            wav_file.writeframes(pcm_audio)
        with audio_path.open("rb") as wav_file:
            response = transcription_client.audio.transcriptions.create(
                file=wav_file,
                model=WHISPER_MODEL,
                language="en",
                prompt=TRANSCRIPTION_PROMPT,
                response_format="verbose_json",
            )
        return response.text or "", getattr(response, "language", None)
    finally:
        if audio_path is not None:
            audio_path.unlink(missing_ok=True)


def _trim_silence(pcm_audio: bytes) -> bytes:
    """Trim quiet WAV edges and retain a short 60 ms safety pad."""
    samples = np.frombuffer(pcm_audio, dtype=np.int16)
    if samples.size == 0:
        return pcm_audio
    frame_size = int(SAMPLE_RATE * 0.02)
    frame_count = (samples.size + frame_size - 1) // frame_size
    padded = np.pad(samples, (0, frame_count * frame_size - samples.size))
    frames = padded.reshape(frame_count, frame_size).astype(np.float32)
    rms = np.sqrt(np.mean(np.square(frames), axis=1))
    active = np.flatnonzero(rms >= VOICE_THRESHOLD)
    if active.size == 0:
        return pcm_audio
    pad_frames = 3
    start = max(0, int(active[0]) - pad_frames) * frame_size
    end = min(samples.size, (int(active[-1]) + pad_frames + 1) * frame_size)
    return samples[start:end].tobytes()


def _is_junk_transcript(text: str, language: str | None = None) -> bool:
    """Reject empty, generic one/two-word noise, and non-English transcripts."""
    clean = re.sub(r"[^a-zA-Z']+", " ", text).strip().lower()
    if language and language.lower() not in {"en", "english"}:
        return True
    if not clean:
        return True
    words = clean.split()
    if len(words) <= 2 and clean not in {"wake up", "wake up edith"}:
        if clean in {"you", "thank you", "thanks", "okay", "ok", "uh", "um", "hmm", "bye"}:
            return True
    # Whisper is explicitly asked for English; reject output dominated by other scripts.
    letters = [character for character in text if character.isalpha()]
    if letters and sum(character.isascii() for character in letters) / len(letters) < 0.8:
        return True
    return False


def _matches_edith_speech(text: str) -> bool:
    """Drop likely acoustic echoes of EDITH's most recent spoken line."""
    heard = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
    spoken = re.sub(r"[^a-z0-9]+", " ", last_edith_spoken.lower()).strip()
    if not heard or not spoken:
        return False
    if heard == spoken or heard in spoken or spoken in heard:
        return True
    return SequenceMatcher(None, heard, spoken).ratio() >= 0.82


def is_wake_phrase(text: str) -> bool:
    """Match wake-up followed by a listed name, close match, or nothing else."""
    words = re.findall(r"[a-z0-9]+", text.lower())
    for index in range(len(words) - 1):
        if words[index:index + 2] != ["wake", "up"]:
            continue
        following = words[index + 2:]
        if not following:
            return True

        spelled_letters = []
        for word in following:
            if len(word) == 1 and word.isalpha():
                spelled_letters.append(word)
            else:
                break
        candidates = [following[0]]
        if spelled_letters:
            candidates.append("".join(spelled_letters))
        for candidate in candidates:
            if candidate in WAKE_WORDS or any(
                SequenceMatcher(None, candidate, wake_word).ratio() >= 0.8
                for wake_word in WAKE_WORDS
            ):
                return True
    return False


def _speak_streamed_answer(
    question: str,
    brain_holder: list[GroqBrain | None],
    attendance_context: dict,
) -> None:
    """Stream text, synthesize ahead in a producer/consumer queue, and play in order."""
    set_status("Thinking")
    text_events: queue.Queue[tuple[str, str | None, float]] = queue.Queue()
    audio_events: queue.Queue[tuple[str, str | None, float, float, float, bool, Path | None]] = queue.Queue()
    started = time.monotonic()

    def stream_in_background() -> None:
        for attempt in range(2):
            try:
                if brain_holder[0] is None:
                    brain_holder[0] = GroqBrain()
                for sentence in brain_holder[0].stream_answer(question, attendance_context):
                    text_events.put(("chunk", sentence, time.monotonic()))
                break
            except Exception as error:
                log_exception("thinking with Groq", error)
                reason = f"{type(error).__name__}: {_safe_groq_error(error)}"
                text_events.put(("attempt_error", reason, time.monotonic()))
                if attempt == 1:
                    event = "timeout" if is_timeout_error(error) else "error"
                    text_events.put((event, None, time.monotonic()))
                else:
                    print("Retrying Groq once.", flush=True)
        text_events.put(("done", None, time.monotonic()))

    def synthesize_in_background() -> None:
        """Consume chunks as they arrive; synthesis overlaps the prior playback."""
        while True:
            event, content, event_time = text_events.get()
            if event == "chunk" and content:
                audio_path = _speech_cache_path(content)
                cached = audio_path.is_file()
                tts_started = time.monotonic()
                try:
                    if not cached:
                        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as audio_file:
                            audio_path = Path(audio_file.name)
                        asyncio.run(asyncio.wait_for(
                            edge_tts.Communicate(content, VOICE_NAME).save(str(audio_path)),
                            timeout=TTS_NETWORK_TIMEOUT_SECONDS,
                        ))
                    audio_events.put(("audio", content, event_time, tts_started, time.monotonic(), cached, audio_path))
                except Exception as error:
                    log_exception("sentence text-to-speech", error)
                    audio_events.put(("tts_error", f"{type(error).__name__}: {_safe_groq_error(error)}", event_time, tts_started, time.monotonic(), False, audio_path))
            elif event == "attempt_error":
                audio_events.put((event, content, event_time, 0.0, time.monotonic(), False, None))
            elif event in {"error", "timeout", "done"}:
                audio_events.put((event, content, event_time, 0.0, time.monotonic(), False, None))
                if event == "done":
                    return

    worker = threading.Thread(target=stream_in_background, daemon=True)
    tts_worker = threading.Thread(target=synthesize_in_background, daemon=True)
    worker.start()
    tts_worker.start()
    first_sentence_at: float | None = None
    first_tts_started: float | None = None
    first_tts_finished: float | None = None
    first_playback_started: float | None = None
    filler_spoken = False
    failed = False
    timed_out = False

    while True:
        timeout = None
        if first_playback_started is None and not filler_spoken:
            timeout = max(0.0, FILLER_DELAY_SECONDS - (time.monotonic() - started))
        try:
            event, content, event_time, synth_started, synth_finished, cached, audio_path = audio_events.get(timeout=timeout)
        except queue.Empty:
            if not filler_spoken:
                speak("One sec.", return_to="thinking")
                filler_spoken = True
            continue

        if event == "audio" and content and audio_path:
            if first_sentence_at is None:
                first_sentence_at = event_time
                first_tts_started = synth_started
                first_tts_finished = synth_finished
                print(
                    f"Thinking to first sentence took {first_sentence_at - last_turn_timing.get('transcribe_finished', started):.2f}s.",
                    flush=True,
                )
            set_status("Speaking")
            dashboard_update("dashboard transcript update", "add_transcript", "EDITH", content)
            try:
                pygame.mixer.music.load(str(audio_path))
                pygame.mixer.music.play()
                playback_started = time.monotonic()
                if first_playback_started is None:
                    first_playback_started = playback_started
                    first_tts_finished = synth_finished
                global last_edith_spoken
                last_edith_spoken = content
                if first_playback_started == playback_started:
                    global last_speech_timing
                    last_speech_timing = {
                        "tts_started": synth_started,
                        "tts_finished": synth_finished,
                        "playback_started": playback_started,
                    }
                while pygame.mixer.music.get_busy():
                    time.sleep(0.02)
            except Exception as error:
                log_exception("speaking streamed answer", error)
                failed = True
            finally:
                try:
                    pygame.mixer.music.stop()
                    pygame.mixer.music.unload()
                except Exception as error:
                    log_exception("streamed audio cleanup", error)
                if not cached:
                    try:
                        audio_path.unlink(missing_ok=True)
                    except OSError as error:
                        log_exception("streamed audio removal", error)
                global ignore_listening_until
                ignore_listening_until = time.monotonic() + AFTER_SPEECH_IGNORE_SECONDS
            set_status("Thinking")
        elif event == "error":
            failed = True
        elif event == "attempt_error" and content:
            dashboard_update(
                "dashboard Groq error transcript",
                "add_transcript",
                "EDITH",
                f"Groq error: {content}",
            )
        elif event == "timeout":
            failed = True
            timed_out = True
        elif event == "tts_error" and content:
            failed = True
            dashboard_update("dashboard TTS error transcript", "add_transcript", "EDITH", f"Speech error: {content}")
            if audio_path is not None and audio_path.exists() and audio_path.parent == Path(tempfile.gettempdir()):
                try:
                    audio_path.unlink(missing_ok=True)
                except OSError as error:
                    log_exception("failed sentence audio cleanup", error)
        elif event == "done":
            break

    worker.join()
    tts_worker.join()
    if timed_out:
        speak(SPEECH_TIMEOUT_MESSAGE, return_to="listening")
    elif failed or first_sentence_at is None:
        speak("Sorry, I couldn’t get an answer right now.", return_to="listening")
    else:
        set_status("Listening")
    timing = last_turn_timing
    if first_playback_started is None and last_speech_timing:
        first_sentence_at = last_speech_timing.get("tts_started", started)
        first_tts_started = last_speech_timing.get("tts_started", started)
        first_tts_finished = last_speech_timing.get("tts_finished", started)
        first_playback_started = last_speech_timing.get("playback_started", time.monotonic())
    end_of_speech = timing.get("end_of_speech", started)
    transcribe_done = timing.get("transcribe_finished", started)
    first_model = first_sentence_at or started
    first_play = first_playback_started or time.monotonic()
    transcribe_seconds = timing.get("transcribe_seconds", 0.0)
    think_seconds = max(0.0, first_model - transcribe_done)
    tts_seconds = max(0.0, (first_tts_finished or first_play) - (first_tts_started or first_model))
    playback_wait = max(0.0, first_play - (first_tts_finished or first_play))
    total = max(0.0, first_play - end_of_speech)
    print(
        f"end-of-speech to first sound: {total:.2f}s "
        f"(transcribe {transcribe_seconds:.2f}s, thinking to first sentence {think_seconds:.2f}s, "
        f"text-to-speech for the first sentence {tts_seconds:.2f}s, playback start {playback_wait:.2f}s)",
        flush=True,
    )


def _run_conversation_active(brain_holder: list[GroqBrain | None]) -> None:
    """Handle successive requests until stop/sleep or 60 seconds without speech."""
    last_request_finished = time.monotonic()

    while True:
        silence_left = CONVERSATION_SILENCE_SECONDS - (time.monotonic() - last_request_finished)
        if silence_left <= 0:
            speak("I’ll be here when you need me. Goodbye.", return_to="sleeping")
            return

        command = listen_for_text(timeout_seconds=silence_left, dashboard_state="listening")
        if command is None:
            speak("I’ll be here when you need me. Goodbye.", return_to="sleeping")
            return
        if not command:
            continue

        words = set(re.findall(r"[a-z]+", command.lower()))
        if "stop" in words or "sleep" in words:
            speak("Going to sleep", return_to="sleeping")
            return

        try:
            attendance_context = _attendance_context_for_question(command)
            _speak_streamed_answer(command, brain_holder, attendance_context)
        except Exception as error:
            log_exception("thinking", error)
            set_status("Listening")
            speak("Sorry, I couldn’t get an answer right now.", return_to="listening")

        last_request_finished = time.monotonic()


def _run_conversation(brain_holder: list[GroqBrain | None]) -> None:
    """Keep a five-minute attendance refresh worker alive only while awake."""
    stop_event, refresh_signal, refresh_thread = _start_attendance_refresher()
    try:
        _run_conversation_active(brain_holder)
    finally:
        stop_event.set()
        refresh_signal.set()
        refresh_thread.join(timeout=2)


def _safe_groq_error(error: Exception) -> str:
    """Print useful API errors while redacting Groq-style secret tokens."""
    message = str(error).replace("\r", " ").replace("\n", " ").strip()
    return re.sub(r"gsk_[A-Za-z0-9_-]+", "[REDACTED]", message)[:500]


def run_voice_assistant() -> None:
    """Listen for a wake phrase, converse until done, then return to wake mode."""
    global dashboard, transcription_client
    try:
        calibrate_microphone()
    except Exception as error:
        log_exception("noise calibration", error)
        set_status("Listening")
    transcription_client = Groq(
        api_key=read_groq_api_key(),
        timeout=GROQ_TIMEOUT_SECONDS,
        max_retries=0,
    )
    dashboard = EdithDashboard()
    try:
        dashboard.start()
    except Exception as error:
        log_exception("dashboard startup", error)
        dashboard = None

    try:
        warm_speech_cache()
    except Exception as error:
        log_exception("speech cache startup", error)

    print(f"EDITH voice is ready. Say: {WAKE_PHRASE}", flush=True)
    recent_heard: deque[str] = deque(maxlen=2)
    cooldown_until = 0.0
    brain_holder: list[GroqBrain | None] = [None]
    while True:
        if time.monotonic() < cooldown_until:
            time.sleep(cooldown_until - time.monotonic())
        heard = listen_for_text(dashboard_state="sleeping")
        recent_heard.append(heard or "")
        if not is_wake_phrase(" ".join(recent_heard)):
            continue

        recent_heard.clear()
        cooldown_until = time.monotonic() + WAKE_COOLDOWN_SECONDS
        set_status("Booting")
        dashboard_update("dashboard window launch", "open_window")
        dashboard_update("dashboard wake transcript", "add_transcript", "You", heard or WAKE_PHRASE)
        speak("Yes, I’m listening.", return_to="listening")
        _run_conversation(brain_holder)


if __name__ == "__main__":
    try:
        pygame.mixer.init()
        run_voice_assistant()
    except KeyboardInterrupt:
        print("EDITH voice stopped.", flush=True)
    except Exception as error:
        log_exception("voice assistant", error)
        set_status("Listening")
