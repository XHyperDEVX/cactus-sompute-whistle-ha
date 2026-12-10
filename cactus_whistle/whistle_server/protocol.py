"""Model-stream options and transcript assembly; no network/model imports."""
from dataclasses import dataclass, field

LANGUAGES = ("en", "de", "fr", "es", "it", "nl", "pl")
RATE = 16000
BYTES_PER_SECOND = RATE * 2
MAX_SECONDS = 120
MAX_AUDIO_BYTES = BYTES_PER_SECOND * MAX_SECONDS
MAX_MESSAGE = 65536


def normalize_language(value: str | None) -> str | None:
    """Map a Wyoming/BCP-47 tag to one language Whistle supports."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Language must be text")
    language = value.replace("_", "-").split("-", 1)[0].lower()
    return language if language in LANGUAGES else None


def parse_keywords(value: str | list[str]) -> list[str]:
    """Validate optional add-on keyword bias phrases."""
    if isinstance(value, str):
        value = value.replace(",", "\n").splitlines()
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError("Keywords must be text or a list of phrases")
    words = list(dict.fromkeys(item.strip() for item in value if item.strip()))
    if len(words) > 100 or any(len(item) > 100 or "\n" in item for item in words):
        raise ValueError("At most 100 keywords, each at most 100 characters")
    if sum(len(item) for item in words) > 4000:
        raise ValueError("Keywords exceed 4000 characters")
    return words


@dataclass
class Transcript:
    """Build the Cactus final text from committed deltas plus a pending tail."""

    committed: list[str] = field(default_factory=list)
    language: str = ""

    def update(self, result: dict, final: bool = False) -> dict:
        text = result.get("text", "").strip()
        if text:
            self.committed.append(text)
        self.language = result.get("language") or self.language
        pending = result.get("pending", "").strip()
        full = " ".join(self.committed + ([pending] if pending else []))
        return {
            "type": "final" if final else "partial",
            "text": full,
            "language": self.language,
        }
