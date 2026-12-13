"""Offline checks for the live runners' explicit opt-in and callback parsing."""

import importlib.util
import sys
from pathlib import Path

import pytest


def test_trusted_runner_refuses_before_loading_provider(monkeypatch, capsys):
    path = Path(__file__).with_name('live_trusted.py')
    spec = importlib.util.spec_from_file_location('auth0_live_runner_guard_test', path)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    monkeypatch.delenv('AUTH0_LIVE_TEST', raising=False)
    monkeypatch.setattr(sys, 'argv', [str(path), 'discover'])
    monkeypatch.setattr(runner, 'load', lambda *_: pytest.fail('provider helper loaded without opt-in'))
    assert runner.main() == 2
    assert 'disabled' in capsys.readouterr().out


def test_consent_callback_fragment_and_origin():
    path = Path(__file__).with_name('live_trusted.py')
    spec = importlib.util.spec_from_file_location('auth0_live_callback_test', path)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    assert runner.callback_parameters('https://test.example/cb#state=s&connect_code=c', 'https://test.example/cb') == (
        's',
        'c',
    )
    with pytest.raises(ValueError):
        runner.callback_parameters('https://evil.example/cb#state=s&connect_code=c', 'https://test.example/cb')
    with pytest.raises(ValueError):
        runner.callback_parameters('https://test.example/cb?state=s&connect_code=c', 'https://test.example/cb')
