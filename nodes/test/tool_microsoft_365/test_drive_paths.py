# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""Regression tests: drive-path segments must be percent-encoded before they
land in a Graph URL.

A raw space in an unencoded ``root:/{path}:`` URL raises
``http.client.InvalidURL``; a raw ``#`` silently truncates the path and
addresses the wrong item. Each service's PATH-branch helper (``wb()`` /
``it()``) encodes each segment of the path (``ai.common.utils.url_path.path_of``)
before interpolating it, while leaving item-id addressing untouched.
"""

from __future__ import annotations

import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

import pytest

_NODES_SRC = Path(__file__).resolve().parents[2] / 'src'
if str(_NODES_SRC) not in sys.path:
    sys.path.insert(0, str(_NODES_SRC))

# Self-sufficient bootstrap: importing the nodes package pulls engine runtime
# modules (depends/rocketlib); stub them if absent so this file never depends
# on a sibling test having run first, then drop what we added.
from unittest.mock import MagicMock

_added = []
for _name in ('depends', 'rocketlib', 'ai', 'ai.common', 'ai.common.utils'):
    if _name not in sys.modules:
        _stub = MagicMock()
        if _name == 'depends':
            _stub.depends = lambda *a, **k: None
        if _name == 'rocketlib':
            _stub.IInstanceBase = object
            _stub.IGlobalBase = object
            _stub.tool_function = lambda **kw: lambda f: f
        sys.modules[_name] = _stub
        _added.append(_name)

_fresh_nodes = 'nodes' not in sys.modules
from nodes.tool_microsoft_365 import graph_client as gc
from nodes.tool_microsoft_365.excel import client as excel_client
from nodes.tool_microsoft_365.onedrive import client as onedrive_client
from nodes.tool_microsoft_365.word import client as word_client

for _name in _added:
    sys.modules.pop(_name, None)
if _fresh_nodes:
    for _name in [k for k in list(sys.modules) if k == 'nodes' or k.startswith('nodes.')]:
        sys.modules.pop(_name, None)


def _resp(body: dict | None = None):
    m = mock.MagicMock()
    m.read.return_value = json.dumps(body or {}).encode()
    m.status = 200
    m.headers = {}
    m.__enter__ = lambda s: s
    m.__exit__ = lambda s, *a: False
    return m


def _auth():
    a = mock.MagicMock()
    a.token.return_value = 'TOK'
    return a


class TestExcelWorkbookPathEncoding:
    def test_space_in_path_is_percent_encoded(self):
        url = excel_client.wb('/me', 'Reports/Q3 Budget.xlsx')
        assert 'Reports/Q3%20Budget.xlsx' in url
        assert ' ' not in url

    def test_hash_in_path_is_percent_encoded_not_truncated(self):
        url = excel_client.wb('/me', 'Notes #1.xlsx')
        assert 'Notes%20%231.xlsx' in url
        assert '#' not in url

    def test_item_id_branch_is_unaffected(self):
        item_id = 'EC61DF107D0F1F05!s1a2b3c4d5e'
        assert excel_client.wb('/me', item_id) == '/me/drive/items/EC61DF107D0F1F05%21s1a2b3c4d5e/workbook'

    def test_bare_workbook_names_are_paths(self):
        # names with spaces/dots (incl. bare 'smoke.xlsx') take the path branch
        assert excel_client.wb('/me', 'Q3 Budget.xlsx') == '/me/drive/root:/Q3%20Budget.xlsx:/workbook'
        assert excel_client.wb('/me', 'smoke.xlsx') == '/me/drive/root:/smoke.xlsx:/workbook'

    def test_request_url_contains_encoded_space(self):
        with mock.patch.object(gc, '_urlopen', return_value=_resp({'value': []})) as u:
            excel_client.request(_auth(), 'GET', excel_client.wb('/me', 'Reports/Q3 Budget.xlsx') + '/worksheets')
            req = u.call_args[0][0]
            assert 'Reports/Q3%20Budget.xlsx' in req.full_url
            assert ' ' not in req.full_url


class TestOneDrivePathEncoding:
    def test_space_in_path_is_percent_encoded(self):
        url = onedrive_client.it('/me', 'Reports/Q3 Budget.xlsx')
        assert 'Reports/Q3%20Budget.xlsx' in url
        assert ' ' not in url

    def test_hash_in_path_is_percent_encoded_not_truncated(self):
        url = onedrive_client.it('/me', 'Notes #1.docx')
        assert 'Notes%20%231.docx' in url
        assert '#' not in url

    def test_item_id_branch_still_uses_seg(self):
        # realistic personal-drive id shape (alnum + '!', 15+ chars)
        item_id = 'EC61DF107D0F1F05!s1a2b3c4d5e'
        # path_segment percent-encodes '!' -> %21; Graph accepts the encoded form
        assert onedrive_client.it('/me', item_id) == '/me/drive/items/EC61DF107D0F1F05%21s1a2b3c4d5e'

    def test_bare_names_are_paths_not_ids(self):
        # Live-Graph finding: a bare folder name with a space was misrouted as
        # an item id (HTTP 400). Names with spaces/dots must take the path branch.
        assert onedrive_client.it('/me', 'RocketRide Smoke') == '/me/drive/root:/RocketRide%20Smoke:'
        assert onedrive_client.it('/me', 'smoke.xlsx') == '/me/drive/root:/smoke.xlsx:'
        assert onedrive_client.it('/me', 'root') == '/me/drive/items/root'

    def test_parent_ref_encodes_paths_and_keeps_ids(self):
        assert onedrive_client.parent_ref('Reports/Q3 Budget') == {'path': '/drive/root:/Reports/Q3%20Budget'}
        assert onedrive_client.parent_ref('EC61DF107D0F1F05!s1a2b3c4d5e') == {'id': 'EC61DF107D0F1F05!s1a2b3c4d5e'}

    def test_request_url_contains_encoded_hash(self):
        with mock.patch.object(gc, '_urlopen', return_value=_resp({'id': '1'})) as u:
            onedrive_client.request(_auth(), 'GET', onedrive_client.it('/me', 'Notes #1.docx'))
            req = u.call_args[0][0]
            assert '%23' in req.full_url
            assert '#' not in req.full_url


class TestWordPathEncoding:
    def test_space_in_path_is_percent_encoded(self):
        url = word_client.it('/me', 'Docs/Meeting Notes.docx')
        assert 'Docs/Meeting%20Notes.docx' in url
        assert ' ' not in url

    def test_hash_in_path_is_percent_encoded_not_truncated(self):
        url = word_client.it('/me', 'Notes #1.docx')
        assert '%23' in url

    def test_item_id_branch_still_uses_seg(self):
        item_id = 'EC61DF107D0F1F05!s1a2b3c4d5e'
        assert word_client.it('/me', item_id) == '/me/drive/items/EC61DF107D0F1F05%21s1a2b3c4d5e'

    def test_bare_names_are_paths_not_ids(self):
        assert word_client.it('/me', 'Meeting Notes.docx') == '/me/drive/root:/Meeting%20Notes.docx:'

    def test_request_url_contains_encoded_space(self):
        with mock.patch.object(gc, '_urlopen', return_value=_resp({'id': '1'})) as u:
            word_client.request(_auth(), 'GET', word_client.it('/me', 'Docs/Meeting Notes.docx'))
            req = u.call_args[0][0]
            assert 'Docs/Meeting%20Notes.docx' in req.full_url
            assert ' ' not in req.full_url


class TestTheActingUserInThePath:
    """The one segment a connection's owner writes: /users/<the user the connection acts for>.

    An app-only call targets ``/users/{upn}``, the Act as user of the Microsoft 365 connection's app
    mode. The name is read once (``acting_user``) and every check and the path use that reading: it
    must be the SAME name in both, and it must stay inside its own segment.
    """

    def test_a_name_that_would_address_another_user_is_encoded_into_its_own_segment(self):
        """A "#" would cut the URL and leave /users/<another name>; encoded, it addresses nobody else."""
        crafted = 'victim@example-other.com#@example.com'

        base = gc.user_base(crafted, False)

        assert base == '/users/victim@example-other.com%23@example.com'
        with mock.patch.object(gc, '_urlopen', return_value=_resp({'id': '1'})) as sent:
            word_client.request(_auth(), 'GET', base)
            url = sent.call_args[0][0].full_url
        # The request carries the whole name: nothing was cut away, and no other user is addressed
        assert url.endswith('/users/victim@example-other.com%23@example.com')
        assert '/users/victim@example-other.com?' not in url
        assert urllib.request.Request(url).selector.endswith('%23@example.com')

    def test_a_guest_user_reaches_graph_with_its_own_name(self):
        """A guest's UPN holds "#EXT#", which belongs to the name and must arrive as part of it."""
        guest = 'name_other.com#EXT#@tenant.onmicrosoft.com'

        base = gc.user_base(guest, False)

        assert base == '/users/name_other.com%23EXT%23@tenant.onmicrosoft.com'
        assert urllib.parse.unquote(base) == f'/users/{guest}'

    def test_a_name_no_directory_writes_is_refused_before_anything_is_sent(self):
        """A character that would leave the segment, whitespace, or a dot segment: the name is wrong, not the encoding.

        ``.`` and ``..`` hold no refused character, but as the whole segment they make ``/users/.`` and
        ``/users/..``, which name no user.
        """
        for name, said in (
            ('other@example.com/../admin@example.com', 'cannot hold'),
            ('user@example.com?$select=id', 'cannot hold'),
            ('user@example.com\\x', 'cannot hold'),
            ('user @example.com', 'cannot hold'),
            ('user@exa\nmple.com', 'cannot hold'),
            ('user@example.com\x01', 'cannot hold'),
            ('.', 'is not a user name'),
            ('..', 'is not a user name'),
            (' .. ', 'is not a user name'),
        ):
            try:
                gc.acting_user(name)
            except ValueError as refusal:
                assert said in str(refusal), name
            else:
                raise AssertionError(f'{name!r} was not refused')

    def test_the_name_checked_is_the_name_used(self):
        """Padding is not part of a name: every check compares what the path is built from.

        Whitespace around the name is dropped, so a padded name is the same name; whitespace inside
        it is refused above, since no directory writes one.
        """
        assert gc.acting_user('  u@example.com  ') == 'u@example.com'
        assert gc.acting_user('u@example.com\n') == 'u@example.com'
        assert gc.user_base('  u@example.com  ', False) == '/users/u@example.com'

    def test_a_user_grant_addresses_itself_and_needs_no_name(self):
        assert gc.user_base('', True) == '/me'
        assert gc.acting_user('') == ''
        assert gc.acting_user(None) == ''

    def test_an_app_that_acts_for_no_user_reaches_no_path(self):
        """The start refuses such a connection first; the path builder refuses it too, never falling back to /me."""
        with pytest.raises(ValueError, match='names no user to act as'):
            gc.user_base('', False)


class TestNoPathArgumentLeavesItsDrive:
    """A file path or an item id a tool is given is one place in the acting user's drive, never a way out of it.

    A ``..`` (or ``.``) segment, an empty one, a backslash, a %-escape or a control character is refused before
    anything is sent: Graph, or a library on the way, may resolve ``..`` and reach another user's drive.
    """

    _OUT = [
        '../../../../users/bob@corp.com/drive/root:/Payroll.xlsx',
        'Docs/../../users/bob@corp.com/drive/root:/Payroll.xlsx',
        'Docs/./a.xlsx',
        'Docs//a.xlsx',
        'Docs\..\a.xlsx',
        'Docs/%2e%2e/a.xlsx',
        'Docs%2Fa.xlsx',
        'Docs/a\x00.xlsx',
    ]

    def _refused(self, build, value):
        try:
            build(value)
        except ValueError:
            return True
        return False

    def test_onedrive_refuses_a_path_or_an_id_that_leaves_its_place(self):
        for value in [*self._OUT, '..']:
            assert self._refused(lambda v: onedrive_client.it('/me', v), value), value
            assert self._refused(onedrive_client.parent_ref, value), value

    def test_excel_refuses_a_path_or_an_id_that_leaves_its_place(self):
        for value in [*self._OUT, '..']:
            assert self._refused(lambda v: excel_client.wb('/me', v), value), value

    def test_word_refuses_a_path_or_an_id_that_leaves_its_place(self):
        for value in [*self._OUT, '..']:
            assert self._refused(lambda v: word_client.it('/me', v), value), value

    def test_a_name_holding_a_hash_question_mark_or_semicolon_stays_inside_its_segment(self):
        url = onedrive_client.it('/me', 'Notes/a#b?c;d.docx')
        assert url == '/me/drive/root:/Notes/a%23b%3Fc%3Bd.docx:'
