"""Write docs/openapi.json from the live app.

    python scripts/generate_openapi.py

Committed rather than generated at build time so a frontend can run its type
generator against a file in the repository, without booting the API or holding
any credentials. Re-run this after changing the route surface.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.main import create_app  # noqa: E402


def main() -> None:
    spec = create_app().openapi()
    target = ROOT / "docs" / "openapi.json"
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(spec, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    operations = sum(len(methods) for methods in spec["paths"].values())
    print(f"wrote {target.relative_to(ROOT)}: {len(spec['paths'])} paths, {operations} operations")


if __name__ == "__main__":
    main()
