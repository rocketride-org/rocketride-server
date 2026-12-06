# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Install the node's pinned google-cloud-firestore before its tests run.

Node tests run under the built engine's interpreter, where the node's
requirements are installed only when the engine imports the node
(``depends()`` at the top of ``IGlobal.py``), and the tests stub ``depends``
to a no-op. ``test_firestore_egress.py`` runs the node's real client against
the pinned release (requirements.txt: google-cloud-firestore==2.34.1), whose
private attributes ``IGlobal.proxied_client`` relies on, so the release is
installed here, as ``nodes/test/scraper_beautifulsoup`` and
``nodes/test/media_inspect`` install theirs: a release missing or other than
the pinned one fails those tests rather than skipping them.
"""

from pathlib import Path

# Captured before sibling test modules are collected: some replace sys.modules['depends'] with a no-op
from depends import load_depends

_NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'db_firestore'

# Module level, so it runs before collection imports the client in the test modules
load_depends(str(_NODE_DIR / 'IGlobal.py'))
