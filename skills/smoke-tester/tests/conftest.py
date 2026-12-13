from __future__ import annotations

from pathlib import Path
import sys

import pytest

SKILL_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL_ROOT / "scripts"))


@pytest.fixture(autouse=True)
def _isolate_cwd_and_env(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("SM_OUTPUT_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
