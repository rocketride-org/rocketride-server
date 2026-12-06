"""Unit tests for rocketlib hosting.py — the flags the engine gives a task.

Each question has its own flag: ``--hosted`` alone does not mean the task
shares the engine's host, and ``--shared-host`` alone does not make it hosted.
The server's settings a task needs (the OAuth broker, the media toolkit's
FFmpeg) ride their own flags too, read exactly as given (R427).
"""

import sys

import pytest

import hosting


@pytest.mark.parametrize(
    ('flags', 'hosted', 'shared_host'),
    [
        ([], False, False),
        (['--hosted'], True, False),
        (['--shared-host'], False, True),
        (['--hosted', '--shared-host'], True, True),
    ],
)
def test_each_flag_answers_its_own_question(monkeypatch, flags, hosted, shared_host):
    monkeypatch.setattr(sys, 'argv', ['engine', 'node.py', *flags])

    assert hosting.is_hosted() is hosted
    assert hosting.is_shared_host() is shared_host


@pytest.mark.parametrize(
    'argv, address',
    [
        (['engine', 'node.py'], None),
        (['engine', 'node.py', '--modelserver='], None),
        (['engine', 'node.py', '--modelserver=localhost:5590'], 'localhost:5590'),
        (['engine', 'node.py', '--modelserver=wss://model.rocketride.dev:443'], 'wss://model.rocketride.dev:443'),
        (['engine', 'node.py', '--modelserver=first', '--modelserver=second'], 'first'),
        (['engine', 'node.py', '--hosted'], None),
    ],
)
def test_model_server_address_reads_the_first_non_empty_flag(monkeypatch, argv, address):
    """The address is returned as given; an empty value is no model server; --hosted alone is none."""
    monkeypatch.setattr(sys, 'argv', argv)
    assert hosting.model_server_address() == address
    assert hosting.delegates_to_model_server() is (address is not None)


# The server's settings a task needs: each reader, its flag, and a value for it
_SETTING_READERS = [
    ('oauth_broker_url', '--oauth-broker=', 'https://broker.corp.example/oauth/'),
    ('media_ffmpeg', '--media-ffmpeg=', 'C:\\Program Files\\ffmpeg\\bin\\ffmpeg.exe'),
    ('media_ffmpeg_timeout', '--media-ffmpeg-timeout=', ' 12.5 '),
]


@pytest.mark.parametrize(('reader', 'flag', 'value'), _SETTING_READERS)
def test_a_setting_flag_is_read_exactly_as_given(monkeypatch, reader, flag, value):
    """The text after the flag comes back untouched: no strip, no parsing, spaces and slashes kept."""
    monkeypatch.setattr(sys, 'argv', ['engine', 'node.py', '--hosted', f'{flag}{value}'])
    assert getattr(hosting, reader)() == value


@pytest.mark.parametrize(('reader', 'flag', 'value'), _SETTING_READERS)
def test_a_setting_flag_absent_or_empty_is_none(monkeypatch, reader, flag, value):
    """No flag is no setting, and neither is an empty one, even with a value after it: the first occurrence wins."""
    monkeypatch.setattr(sys, 'argv', ['engine', 'node.py'])
    assert getattr(hosting, reader)() is None

    monkeypatch.setattr(sys, 'argv', ['engine', 'node.py', flag])
    assert getattr(hosting, reader)() is None

    monkeypatch.setattr(sys, 'argv', ['engine', 'node.py', flag, f'{flag}{value}'])
    assert getattr(hosting, reader)() is None


@pytest.mark.parametrize(('reader', 'flag', 'value'), _SETTING_READERS)
def test_a_setting_flag_first_occurrence_wins(monkeypatch, reader, flag, value):
    """A pipeline's own argument comes after the engine's, so the engine's value is the one read."""
    monkeypatch.setattr(sys, 'argv', ['engine', 'node.py', f'{flag}{value}', f'{flag}other'])
    assert getattr(hosting, reader)() == value


def test_each_setting_reads_only_its_own_flag(monkeypatch):
    """--media-ffmpeg= is not a prefix of --media-ffmpeg-timeout=, and no reader takes another's value."""
    monkeypatch.setattr(sys, 'argv', ['engine', 'node.py', '--media-ffmpeg-timeout=30', '--modelserver=5590'])
    assert hosting.media_ffmpeg() is None
    assert hosting.media_ffmpeg_timeout() == '30'
    assert hosting.oauth_broker_url() is None

    monkeypatch.setattr(sys, 'argv', ['engine', 'node.py', '--media-ffmpeg=/opt/ffmpeg', '--oauth-broker=https://b'])
    assert hosting.media_ffmpeg() == '/opt/ffmpeg'
    assert hosting.media_ffmpeg_timeout() is None
    assert hosting.oauth_broker_url() == 'https://b'
    assert hosting.model_server_address() is None
