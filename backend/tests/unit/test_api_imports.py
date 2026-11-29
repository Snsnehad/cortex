"""The API process stays small until someone searches (TASK-08.02, owner's decision):
building the app must not import the embedding runtime (~240 MiB with the model). (The
`tokenizers` library is imported, by the chunking code, but it costs ~1.4 MiB.)

Checked in a fresh interpreter: in this test process other tests have already imported
fastembed, so ``sys.modules`` here proves nothing."""

import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]

PROBE = """
import sys
from app.config import Settings
from app.main import create_app
create_app(Settings(_env_file=None))
heavy = sorted(m for m in ("fastembed", "onnxruntime") if m in sys.modules)
print(",".join(heavy) or "none")
"""


def test_building_the_api_imports_no_embedding_runtime() -> None:
    result = subprocess.run(  # noqa: S603 (our own interpreter, fixed code)
        [sys.executable, "-c", PROBE],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip().splitlines()[-1] == "none"
