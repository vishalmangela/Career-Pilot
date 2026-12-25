"""Write the API's OpenAPI document to packages/contracts/openapi.json.

    python scripts/export_openapi.py [--check]

The TypeScript client types in apps/web/src/lib/api/schema.d.ts are generated from this file
(`npm run gen:api` in apps/web). ``--check`` exits 1 when the committed file is out of date, for CI.
No database or network access is needed: the document is built from the route definitions.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "packages" / "contracts" / "openapi.json"
for p in (ROOT, *(ROOT / "packages").glob("*"), *(ROOT / "services").glob("*")):
    if p.is_dir() and str(p) not in sys.path:
        sys.path.append(str(p))
os.environ.setdefault("CP_ENV", "test")  # no production key is needed to describe the routes


def document() -> str:
    from cp_api.main import create_app

    spec = create_app().openapi()
    return json.dumps(spec, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> int:
    text = document()
    if "--check" in sys.argv[1:]:
        current = TARGET.read_text(encoding="utf-8") if TARGET.exists() else ""
        if current != text:
            print(f"{TARGET.relative_to(ROOT)} is out of date; run `python scripts/export_openapi.py`", file=sys.stderr)
            return 1
        print("openapi.json is up to date")
        return 0
    TARGET.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {TARGET.relative_to(ROOT)} ({len(json.loads(text)['paths'])} paths)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
