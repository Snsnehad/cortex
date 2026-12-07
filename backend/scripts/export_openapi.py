"""Write the API's OpenAPI document to frontend/src/api/openapi.json (TASK-12.02).

The frontend's TypeScript types are generated from this file (``npm run api:types``), and CI
fails when it no longer matches the code (``--check``). Building the app connects to nothing,
so no database, Redis or Qdrant is needed.

    uv run python -m scripts.export_openapi           # write the file
    uv run python -m scripts.export_openapi --check   # exit 1 if it is out of date
"""

import argparse
import json
import sys
from pathlib import Path

from app.config import Settings
from app.main import create_app

TARGET = Path(__file__).resolve().parents[2] / "frontend" / "src" / "api" / "openapi.json"


def render() -> str:
    schema = create_app(Settings(_env_file=None)).openapi()
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--check", action="store_true", help="fail if the file is out of date")
    args = parser.parse_args()
    current = render()
    if args.check:
        stored = TARGET.read_text(encoding="utf-8") if TARGET.exists() else ""
        if stored != current:
            print(
                f"{TARGET} is out of date: run `uv run python -m scripts.export_openapi` in "
                "backend/ and `npm run api:types` in frontend/, then commit both.",
                file=sys.stderr,
            )
            return 1
        print("OpenAPI document is up to date.")
        return 0
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_bytes(current.encode("utf-8"))
    print(f"Wrote {TARGET}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
