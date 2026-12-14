"""Start ai/eaas.py in SaaS mode with the SaaS extension taken from RRV_SAAS_SRC.

The engine runs Python in isolated mode and adds a project's extension/src only for the
saas repo's own dist layout, so a server worktree has to put it on sys.path itself.
"""

import os
import sys

sys.path.insert(0, os.environ['RRV_SAAS_SRC'])
if '--saas' not in sys.argv:
    sys.argv.append('--saas')

import ai.account  # noqa: E402,F401  selects the SaaS account before eaas imports it
from ai.eaas import main  # noqa: E402

main()
