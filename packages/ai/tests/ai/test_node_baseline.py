# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A run installs the baseline every node assumes: the engine's own `requirements.txt`, beside the engine.

The install is run-path work: `node.py` calls `ai.install_node_baseline()` before
the pipeline loads, and importing `ai` installs nothing for the nodes.
"""

import importlib
import os

import ai


def _engine(monkeypatch, tmp_path, with_requirements=True):
    """Stand an engine executable in `tmp_path`, with or without the baseline beside it."""
    monkeypatch.setattr(ai.sys, 'executable', str(tmp_path / 'engine'))
    if with_requirements:
        (tmp_path / 'requirements.txt').write_text('requests\n')
    return str(tmp_path / 'requirements.txt')


def test_a_run_installs_the_baseline_beside_the_engine(monkeypatch, tmp_path):
    installed = []
    baseline = _engine(monkeypatch, tmp_path)
    monkeypatch.setattr(ai, 'depends', installed.append)

    ai.install_node_baseline()

    assert installed == [baseline]


def test_a_requirements_file_in_a_nodes_folder_is_not_the_baseline(monkeypatch, tmp_path):
    # The baseline is the engine's, not a node folder's: one left in nodes/ is no baseline
    installed = []
    _engine(monkeypatch, tmp_path, with_requirements=False)
    (tmp_path / 'nodes').mkdir()
    (tmp_path / 'nodes' / 'requirements.txt').write_text('requests\n')
    monkeypatch.setattr(ai, 'depends', installed.append)

    ai.install_node_baseline()

    assert installed == []


def test_an_engine_without_the_baseline_installs_nothing(monkeypatch, tmp_path):
    installed = []
    _engine(monkeypatch, tmp_path, with_requirements=False)
    monkeypatch.setattr(ai, 'depends', installed.append)

    ai.install_node_baseline()

    assert installed == []


def test_importing_ai_installs_no_node_baseline(monkeypatch, tmp_path):
    """`import ai` resolves ai's own requirements only; the node baseline waits for the run path."""
    import depends as depends_module

    baseline = _engine(monkeypatch, tmp_path)
    installed = []
    with monkeypatch.context() as patch:
        patch.setattr(depends_module, 'depends', installed.append)
        importlib.reload(ai)
    try:
        assert installed == [ai.CONST_AI_REQUIREMENTS] and baseline not in installed
        assert os.path.exists(baseline)
    finally:
        # Put the real `depends` back on the module for every later test.
        importlib.reload(ai)
