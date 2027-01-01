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

"""
Focused tier/round-trip tests for the Word service.

Real ``IInstance`` method calls with only the HTTP layer
(``graph_client._urlopen``) mocked, mirroring
``test_outlook_calendar.py``'s bootstrap. Tests that manipulate an actual
``.docx`` via ``python-docx`` are skipped (``pytest.importorskip``) when the
dependency is not installed in the current interpreter; the readonly-gate
test needs no docx content and always runs.
"""

from __future__ import annotations

import io
import json
import sys
import types
import urllib.error
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest import mock

import pytest

_TEST_DIR = Path(__file__).resolve().parents[2]  # nodes/test -> nodes
_REPO_ROOT = _TEST_DIR.parent
_NODES_SRC = _TEST_DIR / 'src'
if str(_NODES_SRC) not in sys.path:
    sys.path.insert(0, str(_NODES_SRC))

# Self-sufficient bootstrap (same technique as test_outlook_calendar.py /
# test_outlook_mail_guards.py): stub the engine runtime modules the word
# package imports (depends/rocketlib/ai.common.config), but load the *real*
# ai.common.utils.tool_args module directly by file path — it has no heavy
# deps (json/typing/rocketlib.warning only) — so normalize_tool_input/
# require_str/require_str_list behave exactly as in production instead of
# returning MagicMocks.
_added = []
for _name in ('depends', 'rocketlib', 'ai', 'ai.common'):
    if _name not in sys.modules:
        _stub = types.ModuleType(_name)
        if _name == 'depends':
            _stub.depends = lambda *a, **k: None
        if _name == 'rocketlib':
            _stub.IInstanceBase = object
            _stub.IGlobalBase = object
            _stub.OPEN_MODE = types.SimpleNamespace(CONFIG='CONFIG')
            _stub.warning = lambda *a, **k: None
            _stub.tool_function = lambda **kw: lambda f: f
        sys.modules[_name] = _stub
        _added.append(_name)

if 'ai.common.utils' not in sys.modules:
    _tool_args_path = _REPO_ROOT / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'utils' / 'tool_args.py'
    _spec = spec_from_file_location('ai.common.utils.tool_args', _tool_args_path)
    _tool_args = module_from_spec(_spec)
    sys.modules['ai.common.utils.tool_args'] = _tool_args
    _spec.loader.exec_module(_tool_args)
    _utils_mod = types.ModuleType('ai.common.utils')
    for _n in (
        'normalize_tool_input',
        'optional_str',
        'optional_str_list',
        'optional_bool',
        'require_str',
        'require_str_list',
        'int_arg',
    ):
        setattr(_utils_mod, _n, getattr(_tool_args, _n))
    sys.modules['ai.common.utils'] = _utils_mod
    _added.append('ai.common.utils')
    _added.append('ai.common.utils.tool_args')

_fresh_nodes = 'nodes' not in sys.modules
from nodes.tool_microsoft_365 import graph_client as gc  # noqa: E402
from nodes.tool_microsoft_365.word.IInstance import IInstance  # noqa: E402

from nodes.core.microsoft_access import MicrosoftAccessError, WORD, resolve_microsoft_access  # noqa: E402

for _name in _added:
    sys.modules.pop(_name, None)
if _fresh_nodes:
    for _name in [k for k in list(sys.modules) if k == 'nodes' or k.startswith('nodes.')]:
        sys.modules.pop(_name, None)

try:
    import docx

    HAS_DOCX = True
except ImportError:
    docx = None
    HAS_DOCX = False

requires_docx = pytest.mark.skipif(not HAS_DOCX, reason='python-docx is not installed')


def _json_resp(body: dict, status: int = 200, headers: dict | None = None):
    m = mock.MagicMock()
    m.read.return_value = json.dumps(body).encode()
    m.status = status
    m.headers = headers or {}
    m.__enter__ = lambda s: s
    m.__exit__ = lambda s, *a: False
    return m


def _binary_resp(raw: bytes, status: int = 200):
    m = mock.MagicMock()
    m.read.return_value = raw
    m.status = status
    m.headers = {}
    m.__enter__ = lambda s: s
    m.__exit__ = lambda s, *a: False
    return m


def _http_error(status: int, body: dict | None = None):
    payload = io.BytesIO(json.dumps({'error': body or {}}).encode())
    return urllib.error.HTTPError('u', status, 'err', {}, payload)


def _instance(*, tier: str) -> IInstance:
    inst = IInstance()
    cfg = {'wordAccess': tier}
    access = resolve_microsoft_access(cfg, WORD)
    auth = mock.MagicMock()
    auth.token.return_value = 'TOK'
    # The control's access (its configured tier and gates), resolved once at its start
    inst.IGlobal = types.SimpleNamespace(
        auth=auth, cfg={}, acting='', access=access, signin=None, signed_in=True, renew=lambda server: None, server=None
    )
    # The binding checked the control's scopes against the grant
    inst.__dict__['_graph_scopes_checked'] = True
    return inst


def _build_docx_bytes(*, paragraph_text='hello world', cell_text='foo bar') -> bytes:
    doc = docx.Document()
    doc.add_paragraph(paragraph_text)
    table = doc.add_table(rows=1, cols=1)
    table.rows[0].cells[0].text = cell_text
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _docx_bytes_from(build) -> bytes:
    """Build a docx via a ``build(doc)`` callback (for paragraph/run shapes
    ``_build_docx_bytes`` can't express) and return its saved bytes.
    """
    doc = docx.Document()
    build(doc)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


class TestReadonlyBlocksWrite:
    # These block on IGlobal.access.require_write before any docx content is
    # touched, so they must run even when python-docx is not installed.
    def test_readonly_blocks_create_document(self):
        inst = _instance(tier='readonly')
        with pytest.raises(MicrosoftAccessError, match='read-only'):
            inst.word_create_document({'path': 'Docs/new.docx', 'paragraphs': ['hi']})

    def test_readonly_blocks_replace_text(self):
        inst = _instance(tier='readonly')
        with pytest.raises(MicrosoftAccessError, match='read-only'):
            inst.word_replace_text({'file': 'Docs/doc.docx', 'find': 'foo', 'replace': 'bar'})

    def test_readonly_blocks_append_text(self):
        inst = _instance(tier='readonly')
        with pytest.raises(MicrosoftAccessError, match='read-only'):
            inst.word_append_text({'file': 'Docs/doc.docx', 'paragraphs': ['x']})

    def test_readonly_blocks_export_pdf(self):
        inst = _instance(tier='readonly')
        with pytest.raises(MicrosoftAccessError, match='read-only'):
            inst.word_export_pdf({'file': 'Docs/doc.docx'})


@requires_docx
class TestCreateDocument:
    def test_create_document_builds_a_valid_docx(self):
        inst = _instance(tier='write')
        with mock.patch.object(
            gc, '_urlopen', return_value=_json_resp({'id': 'f1', 'name': 'new.docx', 'webUrl': 'https://x'})
        ) as u:
            out = inst.word_create_document({'path': 'Docs/new.docx', 'paragraphs': ['Hello', 'World']})
            assert out == {'id': 'f1', 'name': 'new.docx', 'webUrl': 'https://x'}
            req = u.call_args[0][0]
            assert req.get_method() == 'PUT'
            assert req.full_url.endswith('/drive/root:/Docs/new.docx:/content')
            assert req.get_header('Content-type') == (
                'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
            )
            # Round-trip: read the paragraphs back out of the PUT body bytes.
            uploaded = docx.Document(io.BytesIO(req.data))
            assert [p.text for p in uploaded.paragraphs] == ['Hello', 'World']
            # No etag on a brand-new file: no If-Match header sent.
            assert req.get_header('If-match') is None


@requires_docx
class TestReplaceText:
    def test_replace_text_counts_paragraph_and_table_cell(self):
        inst = _instance(tier='write')
        original = _build_docx_bytes(paragraph_text='foo is here', cell_text='another foo cell')
        meta_resp = _json_resp({'eTag': '"abc"'})
        content_resp = _binary_resp(original)
        put_resp = _json_resp({'id': 'f1', 'name': 'doc.docx'})
        with mock.patch.object(gc, '_urlopen', side_effect=[meta_resp, content_resp, put_resp]) as u:
            out = inst.word_replace_text({'file': 'Docs/doc.docx', 'find': 'foo', 'replace': 'bar'})
            assert out == {'replacements': 2}
            put_req = u.call_args_list[2][0][0]
            assert put_req.get_method() == 'PUT'
            assert put_req.get_header('If-match') == '"abc"'
            uploaded = docx.Document(io.BytesIO(put_req.data))
            assert uploaded.paragraphs[0].text == 'bar is here'
            assert uploaded.tables[0].rows[0].cells[0].text == 'another bar cell'

    def test_replace_text_with_zero_matches_does_not_upload(self):
        # Regression: a no-op replace must not PUT the document (would bump eTag/mtime).
        inst = _instance(tier='write')
        original = _build_docx_bytes(paragraph_text='nothing here', cell_text='nor here')
        meta_resp = _json_resp({'eTag': '"abc"'})
        content_resp = _binary_resp(original)
        with mock.patch.object(gc, '_urlopen', side_effect=[meta_resp, content_resp]) as u:
            out = inst.word_replace_text({'file': 'Docs/doc.docx', 'find': 'foo', 'replace': 'bar'})
            assert out == {'replacements': 0}
            assert u.call_count == 2
            assert all(c[0][0].get_method() == 'GET' for c in u.call_args_list)

    def test_replace_where_replacement_contains_find_does_not_double_count_or_corrupt(self):
        # Regression: a single-pass replace scanning ONLY the original text.
        # A run-then-paragraph two-pass approach would re-scan the just-written
        # replacement, matching 'foo' again inside 'foobar' and corrupting the
        # result to 'foobarbar is here' with a wrong count of 2.
        inst = _instance(tier='write')
        original = _build_docx_bytes(paragraph_text='foo is here', cell_text='no match here')
        meta_resp = _json_resp({'eTag': '"abc"'})
        content_resp = _binary_resp(original)
        put_resp = _json_resp({'id': 'f1', 'name': 'doc.docx'})
        with mock.patch.object(gc, '_urlopen', side_effect=[meta_resp, content_resp, put_resp]) as u:
            out = inst.word_replace_text({'file': 'Docs/doc.docx', 'find': 'foo', 'replace': 'foobar'})
            assert out == {'replacements': 1}
            put_req = u.call_args_list[2][0][0]
            uploaded = docx.Document(io.BytesIO(put_req.data))
            assert uploaded.paragraphs[0].text == 'foobar is here'

    def test_replace_across_a_run_boundary(self):
        # 'TODO' split into two separate runs ('TO' + 'DO') must still be
        # found and replaced as a whole, with a correct count of 1.
        def _build(doc):
            paragraph = doc.add_paragraph()
            paragraph.add_run('TO')
            paragraph.add_run('DO')
            paragraph.add_run(': fix this')

        original = _docx_bytes_from(_build)
        inst = _instance(tier='write')
        meta_resp = _json_resp({'eTag': '"abc"'})
        content_resp = _binary_resp(original)
        put_resp = _json_resp({'id': 'f1', 'name': 'doc.docx'})
        with mock.patch.object(gc, '_urlopen', side_effect=[meta_resp, content_resp, put_resp]) as u:
            out = inst.word_replace_text({'file': 'Docs/doc.docx', 'find': 'TODO', 'replace': 'DONE'})
            assert out == {'replacements': 1}
            put_req = u.call_args_list[2][0][0]
            uploaded = docx.Document(io.BytesIO(put_req.data))
            assert uploaded.paragraphs[0].text == 'DONE: fix this'

    def test_replace_two_matches_in_one_paragraph_counts_both(self):
        inst = _instance(tier='write')
        original = _build_docx_bytes(paragraph_text='foo and foo again', cell_text='no match here')
        meta_resp = _json_resp({'eTag': '"abc"'})
        content_resp = _binary_resp(original)
        put_resp = _json_resp({'id': 'f1', 'name': 'doc.docx'})
        with mock.patch.object(gc, '_urlopen', side_effect=[meta_resp, content_resp, put_resp]) as u:
            out = inst.word_replace_text({'file': 'Docs/doc.docx', 'find': 'foo', 'replace': 'bar'})
            assert out == {'replacements': 2}
            put_req = u.call_args_list[2][0][0]
            uploaded = docx.Document(io.BytesIO(put_req.data))
            assert uploaded.paragraphs[0].text == 'bar and bar again'

    @staticmethod
    def _add_hyperlink(paragraph, text: str, url: str = 'https://example.com') -> None:
        # python-docx reads hyperlinks but has no API to add one
        from docx.opc.constants import RELATIONSHIP_TYPE
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        r_id = paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
        link = OxmlElement('w:hyperlink')
        link.set(qn('r:id'), r_id)
        run = OxmlElement('w:r')
        t = OxmlElement('w:t')
        t.text = text
        run.append(t)
        link.append(run)
        paragraph._p.append(link)

    def _replace(self, original: bytes, find: str, replace: str):
        inst = _instance(tier='write')
        meta_resp = _json_resp({'eTag': '"abc"'})
        content_resp = _binary_resp(original)
        put_resp = _json_resp({'id': 'f1', 'name': 'doc.docx'})
        with mock.patch.object(gc, '_urlopen', side_effect=[meta_resp, content_resp, put_resp]) as u:
            out = inst.word_replace_text({'file': 'Docs/doc.docx', 'find': find, 'replace': replace})
            return out, docx.Document(io.BytesIO(u.call_args_list[2][0][0].data))

    def test_replace_keeps_hyperlink_text_in_place_once(self):
        # Regression #3874: paragraph.text includes link text but paragraph.runs does
        # not, so the link text was copied into the first run and appeared twice.
        def _build(doc):
            paragraph = doc.add_paragraph('See the ')
            self._add_hyperlink(paragraph, 'foo page')
            paragraph.add_run(' for foo.')
            self._add_hyperlink(doc.add_paragraph(), 'foo')

        out, uploaded = self._replace(_docx_bytes_from(_build), 'foo', 'bar')
        assert out == {'replacements': 3}
        assert uploaded.paragraphs[0].text == 'See the bar page for bar.'
        assert [h.text for h in uploaded.paragraphs[0].hyperlinks] == ['bar page']
        assert uploaded.paragraphs[1].text == 'bar'

    def test_replace_keeps_pictures_and_page_breaks_in_matched_runs(self):
        # Run.text = ... drops every child but w:rPr: a picture in a link or plain run went with it.
        from docx.enum.text import WD_BREAK
        from docx.oxml import OxmlElement

        def _picture_run():
            run = OxmlElement('w:r')
            run.append(OxmlElement('w:drawing'))
            return run

        def _build(doc):
            paragraph = doc.add_paragraph()
            self._add_hyperlink(paragraph, 'foo ')
            paragraph.hyperlinks[0]._hyperlink.append(_picture_run())
            paragraph._p.append(_picture_run())
            paragraph.add_run('foo')
            doc.add_paragraph().add_run('foo').add_break(WD_BREAK.PAGE)

        out, uploaded = self._replace(_docx_bytes_from(_build), 'foo', 'bar')
        assert out == {'replacements': 3}
        p = uploaded.paragraphs[0]._p
        assert uploaded.paragraphs[0].text == 'bar bar'
        assert len(p.xpath('./w:hyperlink/w:r/w:drawing')) == 1
        assert len(p.xpath('./w:r/w:drawing')) == 1
        # The replaced text stays before the page break
        r = uploaded.paragraphs[1]._p.r_lst[0]
        assert [e.tag.split('}')[1] for e in r.xpath('./*[not(self::w:rPr)]')] == ['t', 'br']

    def test_replace_keeps_text_on_its_side_of_a_page_break_or_picture(self):
        # Text after a break or picture was written before it, with the text that preceded it.
        from docx.enum.text import WD_BREAK
        from docx.oxml import OxmlElement

        def _build(doc):
            run = doc.add_paragraph().add_run('foo')
            run.add_break(WD_BREAK.PAGE)
            run.add_text('tail foo')
            paragraph = doc.add_paragraph('foo ')
            picture = OxmlElement('w:r')
            picture.append(OxmlElement('w:drawing'))
            paragraph._p.append(picture)
            paragraph.add_run('foo')
            fo = doc.add_paragraph().add_run('fo')
            fo.add_break(WD_BREAK.PAGE)
            fo.add_text('o')
            # Word's last-rendered page marker holds no content and does not split the text
            hint = doc.add_paragraph().add_run('fo')
            hint._r.append(OxmlElement('w:lastRenderedPageBreak'))
            hint.add_text('o')

        out, uploaded = self._replace(_docx_bytes_from(_build), 'foo', 'bar')
        assert out == {'replacements': 5}
        r = uploaded.paragraphs[0]._p.r_lst[0]
        assert [(e.tag.split('}')[1], e.text) for e in r.xpath('./*[not(self::w:rPr)]')] == [
            ('t', 'bar'),
            ('br', None),
            ('t', 'tail bar'),
        ]
        assert [(run.text, len(run._r.xpath('./w:drawing'))) for run in uploaded.paragraphs[1].runs] == [
            ('bar ', 0),
            ('', 1),
            ('bar', 0),
        ]
        # A match across the break is not replaced
        assert [e.text for e in uploaded.paragraphs[2]._p.xpath('./w:r/w:t')] == ['fo', 'o']
        assert uploaded.paragraphs[3].text == 'bar'

    @pytest.mark.parametrize(
        'wrapper',
        ['ins', 'fldSimple', 'sdt', 'smartTag'],
        ids=['tracked-insertion', 'field', 'content-control', 'smart-tag'],
    )
    def test_replace_leaves_text_in_place_around_an_element_with_text_of_its_own(self, wrapper):
        # The runs either side of such an element were one group: their text was written into the
        # first run, and the element's own text ended up after it
        from docx.oxml import OxmlElement

        def _build(doc):
            paragraph = doc.add_paragraph('Dear foo, you owe ')
            inner = OxmlElement('w:r')
            t = OxmlElement('w:t')
            t.text = '100'
            inner.append(t)
            holder = OxmlElement(f'w:{wrapper}')
            if wrapper == 'sdt':
                content = OxmlElement('w:sdtContent')
                content.append(inner)
                holder.append(content)
            else:
                holder.append(inner)
            paragraph._p.append(holder)
            paragraph.add_run(' dollars to foo.')

        out, uploaded = self._replace(_docx_bytes_from(_build), 'foo', 'bar')
        assert out == {'replacements': 2}
        p = uploaded.paragraphs[0]._p
        assert ''.join(p.xpath('.//w:t/text()')) == 'Dear bar, you owe 100 dollars to bar.'

    @pytest.mark.parametrize(
        'wrapper',
        ['ins', 'fldSimple', 'sdt', 'smartTag'],
        ids=['tracked-insertion', 'field', 'content-control', 'smart-tag'],
    )
    def test_replace_leaves_text_in_place_around_an_element_with_text_of_its_own_in_a_link(self, wrapper):
        # A link's runs were one group, so the text after the element moved before it
        from docx.oxml import OxmlElement

        def _build(doc):
            paragraph = doc.add_paragraph()
            self._add_hyperlink(paragraph, 'Dear foo, you owe ')
            link = paragraph._p[-1]
            inner = OxmlElement('w:r')
            t = OxmlElement('w:t')
            t.text = '100'
            inner.append(t)
            holder = OxmlElement(f'w:{wrapper}')
            if wrapper == 'sdt':
                content = OxmlElement('w:sdtContent')
                content.append(inner)
                holder.append(content)
            else:
                holder.append(inner)
            link.append(holder)
            tail = OxmlElement('w:r')
            t = OxmlElement('w:t')
            t.text = ' dollars to foo.'
            t.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
            tail.append(t)
            link.append(tail)

        out, uploaded = self._replace(_docx_bytes_from(_build), 'foo', 'bar')
        assert out == {'replacements': 2}
        p = uploaded.paragraphs[0]._p
        assert ''.join(p.xpath('./w:hyperlink//w:t/text()')) == 'Dear bar, you owe 100 dollars to bar.'

    def test_replace_leaves_a_match_across_a_tracked_insertion_alone(self):
        from docx.oxml import OxmlElement

        def _build(doc):
            paragraph = doc.add_paragraph('fo')
            ins = OxmlElement('w:ins')
            ins.append(OxmlElement('w:r'))
            paragraph._p.append(ins)
            paragraph.add_run('o')

        inst = _instance(tier='write')
        resps = [_json_resp({'eTag': '"abc"'}), _binary_resp(_docx_bytes_from(_build))]
        with mock.patch.object(gc, '_urlopen', side_effect=resps) as u:
            assert inst.word_replace_text({'file': 'Docs/doc.docx', 'find': 'foo', 'replace': 'bar'}) == {
                'replacements': 0
            }
            assert u.call_count == 2  # nothing uploaded

    @pytest.mark.parametrize(
        'marker',
        [
            'proofErr',
            'bookmarkStart',
            'commentRangeEnd',
            'permStart',
            'permEnd',
            'moveFromRangeEnd',
            'moveToRangeStart',
        ],
    )
    def test_replace_finds_a_match_across_a_marker_without_text(self, marker):
        # Word puts spell-check, bookmark and comment markers between runs; they hold no text
        from docx.oxml import OxmlElement

        def _build(doc):
            paragraph = doc.add_paragraph('fo')
            paragraph._p.append(OxmlElement(f'w:{marker}'))
            paragraph.add_run('o')

        out, uploaded = self._replace(_docx_bytes_from(_build), 'foo', 'bar')
        assert out == {'replacements': 1}
        assert uploaded.paragraphs[0].text == 'bar'

    def test_replace_finds_a_match_across_a_comment_and_keeps_its_reference(self):
        # Word follows commentRangeEnd with a run that holds only w:commentReference
        def _build(doc):
            paragraph = doc.add_paragraph('a ')
            doc.add_comment(paragraph.add_run('red'), text='colour?')
            paragraph.add_run(' car')

        out, uploaded = self._replace(_docx_bytes_from(_build), 'red car', 'blue bike')
        assert out == {'replacements': 1}
        assert uploaded.paragraphs[0].text == 'a blue bike'
        assert len(uploaded.paragraphs[0]._p.xpath('.//w:commentReference')) == 1

    def test_replace_finds_a_match_across_an_empty_text_element(self):
        # python-docx writes an empty w:t for add_text(''); it holds no text, so it splits nothing
        def _build(doc):
            run = doc.add_paragraph().add_run('fo')
            run.add_text('')
            run.add_text('o')

        out, uploaded = self._replace(_docx_bytes_from(_build), 'foo', 'bar')
        assert out == {'replacements': 1}
        assert uploaded.paragraphs[0].text == 'bar'

    def test_replace_leaves_a_match_across_a_link_edge_alone(self):
        def _build(doc):
            self._add_hyperlink(doc.add_paragraph('See fo'), 'o page')

        inst = _instance(tier='write')
        resps = [_json_resp({'eTag': '"abc"'}), _binary_resp(_docx_bytes_from(_build))]
        with mock.patch.object(gc, '_urlopen', side_effect=resps) as u:
            assert inst.word_replace_text({'file': 'Docs/doc.docx', 'find': 'foo', 'replace': 'bar'}) == {
                'replacements': 0
            }
            assert u.call_count == 2  # nothing uploaded

    def test_replace_visits_a_merged_cell_once(self):
        # Regression #3874: row.cells yields a merged cell once per grid column.
        def _build(doc):
            row = doc.add_table(rows=1, cols=2).rows[0]
            row.cells[0].merge(row.cells[1]).text = 'foo cell'

        out, uploaded = self._replace(_docx_bytes_from(_build), 'foo', 'foobar')
        assert out == {'replacements': 1}
        assert uploaded.tables[0].rows[0].cells[0].text == 'foobar cell'


@requires_docx
class TestReadText:
    def test_read_text_joins_paragraphs_and_table_text(self):
        inst = _instance(tier='readonly')
        original = _build_docx_bytes(paragraph_text='line one', cell_text='cell text')
        meta_resp = _json_resp({'eTag': '"abc"'})
        content_resp = _binary_resp(original)
        with mock.patch.object(gc, '_urlopen', side_effect=[meta_resp, content_resp]):
            out = inst.word_read_text({'file': 'Docs/doc.docx'})
            assert out == {'text': 'line one\ncell text'}

    def test_read_text_reads_a_merged_cell_once(self):
        def _build(doc):
            row = doc.add_table(rows=1, cols=2).rows[0]
            row.cells[0].merge(row.cells[1]).text = 'merged'

        inst = _instance(tier='readonly')
        with mock.patch.object(
            gc, '_urlopen', side_effect=[_json_resp({'eTag': '"abc"'}), _binary_resp(_docx_bytes_from(_build))]
        ):
            assert inst.word_read_text({'file': 'Docs/doc.docx'}) == {'text': 'merged'}


@requires_docx
class TestAppendText:
    def test_append_text_adds_paragraphs_and_sends_if_match(self):
        inst = _instance(tier='write')
        original = _build_docx_bytes(paragraph_text='first')
        meta_resp = _json_resp({'eTag': '"xyz"'})
        content_resp = _binary_resp(original)
        put_resp = _json_resp({'id': 'f1', 'name': 'doc.docx'})
        with mock.patch.object(gc, '_urlopen', side_effect=[meta_resp, content_resp, put_resp]) as u:
            inst.word_append_text({'file': 'Docs/doc.docx', 'paragraphs': ['second']})
            put_req = u.call_args_list[2][0][0]
            assert put_req.get_header('If-match') == '"xyz"'
            uploaded = docx.Document(io.BytesIO(put_req.data))
            assert [p.text for p in uploaded.paragraphs][-1] == 'second'


@requires_docx
class TestConflict:
    def test_append_text_conflict_surfaces_as_graph_error(self):
        inst = _instance(tier='write')
        original = _build_docx_bytes()
        meta_resp = _json_resp({'eTag': '"stale"'})
        content_resp = _binary_resp(original)
        with mock.patch.object(gc, '_urlopen', side_effect=[meta_resp, content_resp, _http_error(412)]):
            with pytest.raises(gc.GraphError, match='conflict'):
                inst.word_append_text({'file': 'Docs/doc.docx', 'paragraphs': ['x']})
