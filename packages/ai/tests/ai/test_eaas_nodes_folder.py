# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""ai.eaas: the server refuses to start with a folder of node sources (--nodes, RR_NODES) it cannot read."""

import os

import pytest
import rocketlib

from ai import eaas

needs_non_root = pytest.mark.skipif(os.name != 'posix' or os.geteuid() == 0, reason='root bypasses permission checks')


def _refused(monkeypatch, folder) -> str:
    """The sentence the check stops the start with, for an engine that was given ``folder``."""
    monkeypatch.setattr(rocketlib, 'nodesSourceDir', lambda: str(folder), raising=False)
    with pytest.raises(SystemExit) as refused:
        eaas._require_nodes_folder()
    sentence = str(refused.value)
    assert str(folder) in sentence
    assert '--nodes or RR_NODES' in sentence
    return sentence


def _why(folder) -> str:
    """What this system says when the folder is read: the reason differs between systems (Windows has its own)."""
    with pytest.raises(OSError) as failed:
        os.scandir(folder).close()
    return failed.value.strerror


def test_a_missing_folder_is_refused_by_name(monkeypatch, tmp_path):
    assert _why(tmp_path / 'nodez') in _refused(monkeypatch, tmp_path / 'nodez')


def test_a_file_is_refused_by_name(monkeypatch, tmp_path):
    path = tmp_path / 'nodes'
    path.write_text('')
    assert _why(path) in _refused(monkeypatch, path)


@needs_non_root
def test_a_folder_the_server_cannot_read_is_refused_by_name(monkeypatch, tmp_path):
    path = tmp_path / 'nodes'
    path.mkdir(mode=0o000)
    try:
        assert _why(path) in _refused(monkeypatch, path)
    finally:
        path.chmod(0o700)


@pytest.mark.parametrize('given', [False, True])
def test_no_folder_and_a_good_one_pass(monkeypatch, tmp_path, given):
    monkeypatch.setattr(rocketlib, 'nodesSourceDir', lambda: str(tmp_path) if given else '', raising=False)
    eaas._require_nodes_folder()


async def test_the_start_is_refused_before_any_node_is_loaded(monkeypatch, tmp_path):
    """The check is made by the start itself, ahead of the load that would go on without the folder."""
    for name in (
        '_require_writable_task_data',
        '_require_current_settings',
        '_set_switch_interval',
        '_make_engine_private',
    ):
        monkeypatch.setattr(eaas, name, lambda *args, **kwargs: None)

    async def reachable():
        pass

    loads = []
    monkeypatch.setattr(eaas, '_require_store', reachable)
    monkeypatch.setattr(rocketlib, 'nodesSourceDir', lambda: str(tmp_path / 'nodez'), raising=False)
    monkeypatch.setattr(rocketlib, 'loadInstalledNodes', loads.append, raising=False)

    class _Server:
        def __init__(self, *args, **kwargs):
            pass

        def use(self, module):
            pass

    monkeypatch.setattr(eaas, 'WebServer', _Server)

    with pytest.raises(SystemExit) as refused:
        await eaas.run({'port': 1, 'host': '127.0.0.1'})
    assert 'nodez' in str(refused.value)
    assert loads == []
