"""Local-only Flask HUD for EDITH's voice and attendance status."""

import copy
import logging
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from flask import Flask, jsonify, render_template
from werkzeug.serving import make_server
from edith_log import log_exception


# Flask's local polling endpoint is intentionally quiet in the voice terminal.
logging.getLogger("werkzeug").setLevel(logging.ERROR)


PROJECT_DIR = Path(__file__).resolve().parent
APP = Flask(__name__, template_folder="templates", static_folder="static")


class EdithDashboard:
    """Thread-safe dashboard state plus an isolated app-style browser window."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = {
            "status": "sleeping",
            "attendance": None,
            "transcript": [],
        }
        self._server = None
        self._server_thread = None
        self._watchdog_thread = None
        self._watchdog_stop = threading.Event()
        self._server_lock = threading.Lock()
        self._routes_registered = False
        self._port: int | None = None
        self._last_browser_poll = 0.0
        self._last_window_launch = 0.0

    def start(self) -> None:
        """Start the local web server on an available loopback port."""
        if self._server_thread is not None and self._server_thread.is_alive():
            return

        if not self._routes_registered:
            @APP.get("/")
            def dashboard_page():
                return render_template("dashboard.html")

            @APP.get("/api/state")
            def dashboard_state():
                with self._lock:
                    self._last_browser_poll = time.monotonic()
                    state = copy.deepcopy(self._state)
                return jsonify(state)

            self._routes_registered = True

        self._start_server()
        if self._watchdog_thread is None or not self._watchdog_thread.is_alive():
            self._watchdog_stop.clear()
            self._watchdog_thread = threading.Thread(
                target=self._watch_server,
                name="edith-dashboard-watchdog",
                daemon=True,
            )
            self._watchdog_thread.start()

    def _start_server(self) -> None:
        """Bind the server and run it in a monitored daemon thread."""
        with self._server_lock:
            if self._server_thread is not None and self._server_thread.is_alive():
                return
            old_server = self._server
            if old_server is not None:
                try:
                    old_server.server_close()
                except Exception as error:
                    log_exception("dashboard server close", error)
            requested_port = self._port or 0
            self._server = make_server("127.0.0.1", requested_port, APP, threaded=True)
            self._port = self._server.server_port
            self._server_thread = threading.Thread(
                target=self._serve_server,
                args=(self._server,),
                name="edith-dashboard-server",
                daemon=True,
            )
            self._server_thread.start()

    @staticmethod
    def _serve_server(server) -> None:
        try:
            server.serve_forever()
        except BaseException as error:
            log_exception("dashboard server loop", error)

    def _watch_server(self) -> None:
        """Report server exits and restart the local API on its previous port."""
        while not self._watchdog_stop.wait(1.0):
            thread = self._server_thread
            if thread is None or thread.is_alive():
                continue
            log_exception("dashboard watchdog", RuntimeError("Dashboard server stopped; restarting it."))
            try:
                self._start_server()
            except Exception as error:
                log_exception("dashboard server restart", error)

    @property
    def url(self) -> str:
        if self._port is None:
            raise RuntimeError("The dashboard server has not started.")
        return f"http://127.0.0.1:{self._port}/"

    def set_state(self, status: str) -> None:
        """Update the orb animation and status line."""
        with self._lock:
            self._state["status"] = status

    def add_transcript(self, speaker: str, text: str) -> None:
        """Append a transcript item and keep only the latest 60 lines."""
        if not text.strip():
            return
        with self._lock:
            transcript = self._state["transcript"]
            transcript.append(
                {
                    "id": transcript[-1]["id"] + 1 if transcript else 1,
                    "speaker": speaker,
                    "text": text.strip(),
                    "time": time.strftime("%H:%M:%S"),
                }
            )
            del transcript[:-60]

    def update_attendance(self, snapshot: dict | None) -> None:
        """Publish the latest subject rows and overall percentage to the HUD."""
        with self._lock:
            self._state["attendance"] = copy.deepcopy(snapshot)

    def open_window(self) -> None:
        """Open the HUD in an app window with a profile separate from Amizone."""
        self.start()
        now = time.monotonic()
        with self._lock:
            browser_is_open = now - self._last_browser_poll < 4.0
            recently_launched = now - self._last_window_launch < 4.0
            if browser_is_open or recently_launched:
                return
            self._last_window_launch = now

        browser_path, browser_kind = self._find_browser()
        if browser_path is None:
            print(f"EDITH dashboard: open {self.url} in a browser app window.", flush=True)
            return

        profile = PROJECT_DIR / ".edith_ui_profile"
        arguments = [
            str(browser_path),
            f"--user-data-dir={profile}",
            f"--app={self.url}",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        creation_flags = getattr(subprocess, "DETACHED_PROCESS", 0) if os.name == "nt" else 0
        try:
            subprocess.Popen(
                arguments,
                cwd=str(PROJECT_DIR),
                close_fds=True,
                creationflags=creation_flags,
            )
            print(f"EDITH dashboard opened in {browser_kind} app mode.", flush=True)
        except OSError as error:
            print(f"EDITH dashboard could not open a window ({type(error).__name__}).", flush=True)
            print(f"Open this local address manually: {self.url}", flush=True)

    @staticmethod
    def _find_browser() -> tuple[Path | None, str | None]:
        """Prefer Edge for a separate app window; fall back to isolated Chrome."""
        browser_options = (
            ("msedge", "Microsoft Edge", "Microsoft\\Edge\\Application\\msedge.exe"),
            ("chrome", "Google Chrome", "Google\\Chrome\\Application\\chrome.exe"),
        )
        for command, label, relative_path in browser_options:
            executable = shutil.which(command)
            if executable:
                return Path(executable), label
            for base_name in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
                base = os.environ.get(base_name)
                if base:
                    candidate = Path(base) / relative_path
                    if candidate.exists():
                        return candidate, label
        return None, None
