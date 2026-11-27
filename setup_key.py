"""Store a pasted Groq API key without echoing the full value."""

import getpass
import unicodedata
from pathlib import Path


def clean_key(value: str) -> str:
    """Remove whitespace, quotes, and invisible formatting characters."""
    quote_marks = {'"', "'", "`"}
    removable_categories = {"Cc", "Cf", "Cs", "Pi", "Pf", "Zl", "Zp", "Zs"}
    return "".join(
        character
        for character in value
        if not character.isspace()
        and character not in quote_marks
        and unicodedata.category(character) not in removable_categories
    )


def remove_key_lines(env_txt: Path) -> None:
    """Remove Groq key assignments from .env.txt while preserving other lines."""
    if not env_txt.exists():
        return

    kept_lines = []
    for line in env_txt.read_text(encoding="utf-8").splitlines(keepends=True):
        name, separator, _value = line.strip().partition("=")
        if separator and name.strip() == "GROQ_API_KEY":
            continue
        kept_lines.append(line)
    env_txt.write_text("".join(kept_lines), encoding="utf-8")


PROJECT_DIR = Path(__file__).resolve().parent

def main() -> None:
    pasted_key = getpass.getpass("Paste your Groq API key (input hidden): ")
    pasted_key = pasted_key.strip()
    if pasted_key.startswith("GROQ_API_KEY="):
        pasted_key = pasted_key.split("=", 1)[1]

    key = clean_key(pasted_key)
    if not key:
        print("No key was entered; files were left unchanged.")
        return

    (PROJECT_DIR / ".env").write_text(f"GROQ_API_KEY={key}\n", encoding="utf-8")
    remove_key_lines(PROJECT_DIR / ".env.txt")
    print(f"Saved key. Length: {len(key)}; first 4 characters: {key[:4]}")


if __name__ == "__main__":
    main()
