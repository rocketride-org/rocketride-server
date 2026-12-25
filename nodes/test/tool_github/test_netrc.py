# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A .netrc on the engine host never replaces the token tool_github sends to GitHub."""

import requests

from ._stubs import scoped_stubs

TOKEN = 'ghp_node-test-token'  # gitleaks:allow


def test_a_netrc_entry_for_github_does_not_replace_the_token(tmp_path, monkeypatch):
    # The engine host's own login for api.github.com, which requests would read for a request naming no auth
    netrc = tmp_path / '.netrc'
    netrc.write_text('machine api.github.com login engine-user password engine-password\n', encoding='utf-8')
    monkeypatch.setenv('NETRC', str(netrc))

    sent = []

    def capture(adapter, request, **kwargs):
        sent.append(request.headers.get('Authorization'))
        response = requests.Response()
        response.status_code = 200
        response._content = b'{}'
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, 'send', capture)

    with scoped_stubs():
        from tool_github.github_client import GITHUB_COM_API_URL, Api, _send

        _send(TOKEN, 'GET', '/user', api=Api.of(GITHUB_COM_API_URL), timeout=5)

    assert sent == [f'Bearer {TOKEN}']
