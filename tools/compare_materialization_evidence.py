"""Compare two public materialization receipts."""
import hashlib
import json
from pathlib import Path
import sys


def compare(a, b):
    if not isinstance(a, dict) or not isinstance(b, dict):
        raise ValueError("Invalid evidence object")
    if a.get("result") != "PASS" or b.get("result") != "PASS":
        raise ValueError("Both replicas must pass")
    if not isinstance(a.get("controls"), dict) or not a["controls"] or a != b:
        raise ValueError("Independent evidence differs or controls are empty")
    return hashlib.sha256(json.dumps(a, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


if __name__ == "__main__":
    try:
        print("Matching evidence SHA-256:", compare(*(json.loads(Path(p).read_text()) for p in sys.argv[1:])))
    except (ValueError, OSError, TypeError) as exc:
        raise SystemExit(str(exc))
