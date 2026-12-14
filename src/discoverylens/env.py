"""Load local settings from a `.env` file without overriding the real environment.

Deliberately tiny (no python-dotenv dependency): `KEY=VALUE` lines, optional
`export ` prefix, optional matching quotes, `#` comments. A variable already set
in the process environment always wins. Empty values are skipped, so a template
line such as `ANTHROPIC_API_KEY=` never masks anything. Values are never logged
or returned, only the names that were set.

`DISCOVERYLENS_ENV_FILE` points to another file; set it to an empty string to
disable loading (the test suite does this so a developer's real key can never
reach a test).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

DEFAULT_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def load_env_file(path: Path | str | None = None) -> list[str]:
    """Set variables from the file that are not already set. Returns the names set (never values)."""
    if path is None:
        configured = os.environ.get("DISCOVERYLENS_ENV_FILE")
        if configured is not None and not configured.strip():
            return []
        path = Path(configured) if configured else DEFAULT_ENV_FILE
    path = Path(path)
    if not path.is_file():
        return []
    loaded = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _LINE.match(line)
        if not match:
            continue
        name, value = match.groups()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if value and name not in os.environ:
            os.environ[name] = value
            loaded.append(name)
    return loaded
