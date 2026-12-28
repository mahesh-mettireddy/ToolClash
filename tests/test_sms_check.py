"""Wrapper so unittest discover executes examples/sms/check_sms.py unchanged."""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
SMS_SCRIPT = ROOT_DIR / "examples" / "sms" / "check_sms.py"

if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

with patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED": "1", "GEMINI_API_KEY": ""}):
    spec = importlib.util.spec_from_file_location("toolclash_sms_check", SMS_SCRIPT)
    assert spec is not None and spec.loader is not None
    _mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(_mod)

SmsCheck = _mod.SmsCheck

if __name__ == "__main__":
    unittest.main()
