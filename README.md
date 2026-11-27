# EDITH

EDITH is a local voice assistant project for reading attendance from your own Amizone dashboard. It can show a small HUD, read attendance summaries, and answer general questions using Groq. You sign in yourself in Chrome; EDITH does not ask for or store your Amizone password.

## What EDITH does

- Connects to your open Chrome session through the local debugging port.
- Reads attendance details from the Amizone page after you have signed in.
- Shows attendance and a voice transcript in a local dashboard.
- Uses Groq for speech recognition and spoken questions. The project sends audio and questions to Groq for processing.

## Windows setup

### 1. Install Python

Install Python 3.13 from [python.org](https://www.python.org/downloads/windows/). In the installer, enable the Python launcher (`py`). Open PowerShell in this project folder and confirm it is available:

```powershell
py -3.13 --version
```

### 2. Create a virtual environment and install packages

Run these commands in PowerShell from the project folder:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 3. Create a Groq API key

Create a GroqCloud account and an API key at [Groq API Keys](https://console.groq.com/keys). Use the available free access if offered for your account, and keep the key private. The project’s `.gitignore` keeps `.env` files out of Git.

Copy the example settings file, then run the setup helper. It asks for the key with hidden input and writes it to `.env` beside the script. The helper preserves `USER_NAME` when present. Optionally edit the `USER_NAME` line in `.env` before running the helper; leave it as `friend` to use the default:

```powershell
Copy-Item .env.example .env
.\.venv\Scripts\python.exe setup_key.py
```

### 4. Start Chrome and log in by hand

Open Chrome with the remote debugging port enabled. This PowerShell snippet checks the usual install locations, then tries `chrome.exe` on `PATH`:

```powershell
$chromeCandidates = @(
    "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
    "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
    "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
)
$chrome = $chromeCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $chrome) { $chrome = (Get-Command chrome.exe -ErrorAction Stop).Source }
$profile = Join-Path (Get-Location) ".chrome_profile"
Start-Process -FilePath $chrome -ArgumentList @(
    "--remote-debugging-port=9222",
    "--user-data-dir=$profile",
    "https://amizone.net/"
)
```

If Amizone asks you to sign in or verify, complete that step yourself in Chrome. Keep that Chrome window open.

### 5. Run EDITH

In PowerShell, from the project folder, run:

```powershell
.\.venv\Scripts\python.exe voice.py
```

Say “Wake up E.D.I.T.H” to begin. You can also double-click `start_edith.bat`; it finds Chrome, opens it with port 9222 and the project-local profile, waits briefly, and starts the voice assistant. Log in to Amizone by hand if needed. Say “stop” or “sleep” to return to wake-word listening; press Ctrl+C in the terminal to quit.

## Troubleshooting

### Chrome port 9222 is not reachable

Close the EDITH Chrome window and start it again with `--remote-debugging-port=9222`, as shown above. Keep that Chrome window open while EDITH runs. If Chrome was already open without the debugging option, close it first and restart it using the command or `start_edith.bat`.

### Amizone shows a verification screen

Complete sign-in or verification yourself in the visible Chrome window, then wait for the dashboard to load and retry. EDITH does not bypass or automate verification.

### The Groq key is missing

Run `setup_key.py` again and enter the key in its hidden prompt. Check that `.env` is beside `brain.py` and contains a `GROQ_API_KEY` line. Never share the key in chat or source code.

### Microphone problems

In Windows Settings, allow desktop apps to use the microphone and choose the intended input device. Close other apps that may be using the microphone, then restart EDITH so it can recalibrate. If needed, reinstall dependencies with `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`.

## Disclaimer

Unofficial student project, not affiliated with Amity University. It runs only on your own computer, reads only your own Amizone page after you log in yourself, and never stores your password. It does not bypass any verification. Voice and questions are sent to Groq to be processed. Use at your own risk and follow your university's rules.
