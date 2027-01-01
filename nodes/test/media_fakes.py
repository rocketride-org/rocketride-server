# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The media base's stand-ins, shared with the ai tests and loaded from there by path."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[2] / 'packages' / 'ai' / 'tests' / 'ai' / 'common' / 'media' / 'media_fakes.py'
_spec = importlib.util.spec_from_file_location('nodes_test_media_fakes', _PATH)
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)

FakeClock = _module.FakeClock
FakeFiles = _module.FakeFiles
fake_node = _module.fake_node
question = _module.question
