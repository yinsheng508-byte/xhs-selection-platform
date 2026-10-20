"""A recent local heartbeat means process liveness, including access pause."""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

try:
    value = json.loads(Path(sys.argv[1]).read_text())
    age = (datetime.now(UTC) - datetime.fromisoformat(value["at"])).total_seconds()
    sys.exit(0 if 0 <= age < 180 else 1)
except (OSError, KeyError, ValueError, TypeError):
    sys.exit(1)
