# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The detector model's download goes where the operator's outbound setting says.

The model is fetched once, on first use, from a fixed https URL, and checked against its pinned
checksum. Behind an operator's proxy the fetch must go through that proxy and trust the operator's
CA (a proxy that inspects TLS signs with it); it must never follow a proxy the engine's
environment names. No connection is opened here: each one is recorded where it would go.
"""

import sys
import urllib.error
from pathlib import Path

import pytest

NODES_SRC = Path(__file__).parent.parent.parent / 'src' / 'nodes'
# Move to the front rather than "insert only if absent": another test dir already on
# sys.path can hold a package with the same name as the node (see #1687).
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from image_orient import detect  # noqa: E402

from .._operator_ca import common_names, no_operator_ca, opened_connections, operator_setting, private_ca  # noqa: E402


def test_the_model_download_goes_through_the_operators_proxy_and_trusts_its_ca(monkeypatch, tmp_path):
    # Failing first: the download built an opener with no proxy and urllib's own roots, so behind an operator's
    # proxy it went direct (or failed) and never trusted the operator's CA
    pem = private_ca('Model download test operator CA')
    operator_setting(monkeypatch, proxy='http://proxy.corp.example:3128', proxy_auth='ops:pw', ca_pem=pem)
    opened = opened_connections(monkeypatch)
    with pytest.raises(urllib.error.URLError):
        detect._fetch(detect.MODEL_URL, str(tmp_path / detect.MODEL_FILE))
    [connection] = opened
    assert (connection['host'], connection['port']) == ('proxy.corp.example', 3128)
    assert connection['tunnel'] == 'media.githubusercontent.com'
    assert 'Model download test operator CA' in common_names(connection['context'])


def test_unset_the_model_download_follows_no_proxy_the_environment_names(monkeypatch, tmp_path):
    # No operator setting: straight to the model's host, whatever HTTPS_PROXY says
    monkeypatch.setenv('HTTPS_PROXY', 'http://env-proxy.example:3128')
    monkeypatch.setenv('https_proxy', 'http://env-proxy.example:3128')
    no_operator_ca(monkeypatch)
    opened = opened_connections(monkeypatch)
    with pytest.raises(urllib.error.URLError):
        detect._fetch(detect.MODEL_URL, str(tmp_path / detect.MODEL_FILE))
    [connection] = opened
    assert (connection['host'], connection['tunnel']) == ('media.githubusercontent.com', None)


def test_the_model_download_goes_through_an_https_operator_proxy(monkeypatch, tmp_path):
    # Failing first: with an https:// operator proxy the download went direct to the model host, and warned
    from .._operator_ca import dialed

    operator_setting(monkeypatch, proxy='https://proxy.corp.example:8443', proxy_auth='ops:pw')
    sockets = dialed(monkeypatch)
    with pytest.raises(urllib.error.URLError):
        detect._fetch(detect.MODEL_URL, str(tmp_path / detect.MODEL_FILE))
    assert sockets == [('proxy.corp.example', 8443)]
