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
    ],
)
def test_model_server_address_reads_the_first_non_empty_flag(monkeypatch, argv, address):
    """The address is returned as given; an empty value is no model server."""
    monkeypatch.setattr(sys, 'argv', argv)
    assert hosting.model_server_address() == address
    assert hosting.delegates_to_model_server() is (address is not None)


# The server's settings a task needs: each reader, its flag, and a value for it
def test_a_setting_flag_is_read_exactly_as_given(monkeypatch):
    """The text after the flag comes back untouched: no strip, no parsing, spaces kept."""
    monkeypatch.setattr(sys, 'argv', ['engine', 'node.py', '--hosted', '--media-ffmpeg-timeout= 12.5 '])
    assert hosting.media_ffmpeg_timeout() == ' 12.5 '


def test_a_setting_flag_absent_or_empty_is_none(monkeypatch):
    """No flag is no setting, and neither is an empty one, even with a value after it: the first occurrence wins."""
    monkeypatch.setattr(sys, 'argv', ['engine', 'node.py'])
    assert hosting.oauth_broker_url() is None

    monkeypatch.setattr(sys, 'argv', ['engine', 'node.py', '--oauth-broker='])
    assert hosting.oauth_broker_url() is None

    monkeypatch.setattr(sys, 'argv', ['engine', 'node.py', '--oauth-broker=', '--oauth-broker=https://b'])
    assert hosting.oauth_broker_url() is None


def test_a_setting_flag_first_occurrence_wins(monkeypatch):
    """A pipeline's own argument comes after the engine's, so the engine's value is the one read."""
    monkeypatch.setattr(sys, 'argv', ['engine', 'node.py', '--media-ffmpeg=/opt/ffmpeg', '--media-ffmpeg=other'])
    assert hosting.media_ffmpeg() == '/opt/ffmpeg'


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
