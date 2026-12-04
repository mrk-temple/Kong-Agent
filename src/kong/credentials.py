"""Read an explicitly labeled provider key without copying or displaying it."""
from pathlib import Path
import re

from pydantic import SecretStr


def read_api_key_file(path, label="deepseek") -> SecretStr:
    if label not in {"deepseek", "mimo"}:
        raise ValueError("API key file requires a supported provider label")
    try:
        lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        raise ValueError("Cannot read the configured API key file") from None
    keys = set()
    if label == "mimo":
        for line in lines:
            match = re.fullmatch(r"\s*Mimo\s*API\s*Key\s*[:：=]\s*(\S+)\s*", line, re.I)
            if match:
                keys.add(match.group(1).strip("\"'"))
    else:
        for index, line in enumerate(lines):
            label_match = re.search(r"(?<![A-Za-z0-9])deepseek(?=$|[^A-Za-z0-9]|api)", line, re.I)
            if not label_match:
                continue
            # A multi-provider file must never fall back to its first bare key.
            suffix = line[label_match.end():]
            matches = re.findall(r"\bsk-[A-Za-z0-9_-]{16,}\b", suffix)
            if not matches and index + 1 < len(lines):
                following = lines[index + 1].strip().strip("\"'")
                if re.fullmatch(r"sk-[A-Za-z0-9_-]{16,}", following):
                    matches = [following]
            keys.update(matches)
    if len(keys) != 1:
        raise ValueError(f"Expected exactly one clearly labeled {label} API key in the configured file")
    return SecretStr(next(iter(keys)))
