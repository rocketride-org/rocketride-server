# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
pymilvus reads no .env in a task subprocess (E4).

pymilvus calls ``load_dotenv()`` when it is imported (``pymilvus.settings``).
With no path, python-dotenv takes a .env in the working directory (a script
run with ``-c``) or walks up from pymilvus's own directory (a script run from
a file, as node.py is), which reaches the engine's .env beside engine.exe.
The server sets ``PYTHON_DOTENV_DISABLED=1`` in every task subprocess's
environment (``task_engine.CONST_DOTENV_DISABLED_ENV``), and python-dotenv
then loads nothing. Each case runs pymilvus's import in a fresh interpreter
(this engine's), with a .env in its working directory naming a Milvus URI
and a variable no environment holds.
"""

import os
import subprocess
import sys

import pytest

pytest.importorskip('pymilvus')
pytest.importorskip('dotenv')

#: What the .env says: a Milvus URI pymilvus reads into its settings, and a name no environment holds.
DOTENV = 'MILVUS_URI=http://dotenv-milvus.invalid:19530\nRR_TEST_DOTENV_MARKER=from-the-dotenv\n'

#: Imports pymilvus (which loads a .env) and reports what reached its settings and the environment.
PROBE = (
    "import os, pymilvus.settings as s; print(repr(s.Config.MILVUS_URI), repr(os.environ.get('RR_TEST_DOTENV_MARKER')))"
)


def _probe(tmp_path, disabled):
    """Run the probe in a fresh interpreter with a .env in its working directory; returns its line."""
    (tmp_path / '.env').write_text(DOTENV)
    env = {k: v for k, v in os.environ.items() if not k.startswith('MILVUS_') and k != 'RR_TEST_DOTENV_MARKER'}
    env.pop('PYTHON_DOTENV_DISABLED', None)
    if disabled is not None:
        env['PYTHON_DOTENV_DISABLED'] = disabled
    done = subprocess.run(
        [sys.executable, '-c', PROBE], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120
    )
    lines = [line for line in done.stdout.splitlines() if line.startswith("'")]
    assert done.returncode == 0 and lines, done.stderr[-2000:]
    return lines[-1]


def test_without_the_switch_pymilvus_loads_the_dotenv(tmp_path):
    # the control: the probe sees a load when one happens
    assert _probe(tmp_path, None) == "'http://dotenv-milvus.invalid:19530' 'from-the-dotenv'"


def test_with_the_switch_the_task_environment_gets_a_dotenv_changes_nothing(tmp_path):
    # what every task subprocess gets from the server
    assert _probe(tmp_path, '1') == "'' None"
