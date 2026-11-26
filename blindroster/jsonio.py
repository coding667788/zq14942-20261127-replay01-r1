from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


def load_json_file(path: str | Path) -> Any:
    """Load UTF-8 JSON. utf-8-sig also accepts a Windows BOM harmlessly."""
    p = Path(path)
    with p.open("r", encoding="utf-8-sig") as f:
        return json.load(f)


def dump_json_text(obj: Any, *, indent: int | None = 2) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=indent, sort_keys=False)


def write_json_file(path: str | Path, obj: Any) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="\n") as f:
        f.write(dump_json_text(obj))
        f.write("\n")


def canonical_json(obj: Any) -> str:
    """Stable semantic serialization for content hashes and on-disk snapshots."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def content_hash(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()
