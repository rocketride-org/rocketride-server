# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""The pipeline store block and the per-pipe packer (plan 9): one .pipe, its
declared readme and icon, and the files the README references.
"""

import io
import json
import os
import zipfile

import pytest
from linear_time import assert_linear_time

from rocketride._app_scaffold import PLACEHOLDER_ICON_SVG
from rocketride._pipe_bundle import (
    MAX_PIPE_BUNDLE_BYTES,
    MAX_PIPE_BUNDLE_FILES,
    PIPE_ICON_SVG,
    _decode_attribute,
    default_store_block,
    pack_pipe,
    pipe_store_files,
    scaffold_pipe,
    scan_readme_references,
    validate_store_block,
)


def _folder(tmp_path, folder: str, files: dict) -> str:
    """Write files under pipelines/<folder>/ and return the folder."""
    root = tmp_path / 'pipelines' / folder
    root.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding='utf-8')
    return str(root)


def _pipe_json(store=None) -> str:
    """A pipe JSON with the given store block (omitted when None)."""
    pipe = {'schema': 2, 'components': [], 'project_id': 'docBrain', 'name': 'Doc Brain'}
    if store is not None:
        pipe['store'] = store
    return json.dumps(pipe)


STORE = {**default_store_block(), 'tagline': 'Reads documents', 'icon': './icon.svg'}


def _default_block_without_readme() -> dict:
    """The default block without its readme: what the packer adds when no README.md sits beside the pipe."""
    block = dict(default_store_block())
    del block['readme']
    return block


def test_the_default_block_names_a_readme_and_no_icon_and_is_fresh_each_call():
    assert default_store_block() == {
        'version': '1.0.0',
        'tagline': '',
        'categories': ['pipeline'],
        'tags': [],
        'readme': './README.md',
        'links': {},
        'mode': 'free',
        'billing': {'plans': []},
    }
    assert 'icon' not in default_store_block()
    assert default_store_block() is not default_store_block()
    # The placeholder stays in the module for a pipeline that wants one
    assert PIPE_ICON_SVG == PLACEHOLDER_ICON_SVG


def test_validate_accepts_the_default_block_and_names_bad_keys_modes_and_paths():
    assert validate_store_block(default_store_block()) == default_store_block()
    with pytest.raises(ValueError, match='unknown key "publisher"'):
        validate_store_block({'publisher': 'acme'})
    with pytest.raises(ValueError, match='store.mode must be free, subscription, paywall'):
        validate_store_block({'mode': 'usage'})
    with pytest.raises(ValueError, match='store.icon must stay inside'):
        validate_store_block({'icon': '../x.svg'})
    with pytest.raises(ValueError, match='store.readme must be a path relative'):
        validate_store_block({'readme': '/etc/README.md'})
    with pytest.raises(ValueError, match='store.tags must be a list of strings'):
        validate_store_block({'tags': ['a', 1]})
    with pytest.raises(ValueError, match='store.links'):
        validate_store_block({'links': {'docs': 1}})
    with pytest.raises(ValueError, match='amountCents'):
        validate_store_block({'billing': {'plans': [{'amountCents': 'free'}]}})
    with pytest.raises(ValueError, match='must be a JSON object'):
        validate_store_block([])


def test_validate_applies_the_server_doors_declared_path_and_billing_shape_rules():
    """What the server refuses as written, the client refuses first: a foldable '..', an extra billing key, a non-object plan."""
    with pytest.raises(ValueError, match='store.icon must stay inside'):
        validate_store_block({'icon': 'a/../icon.svg'})
    assert validate_store_block({'readme': ' docs/README.md '})['readme'] == 'docs/README.md'
    with pytest.raises(ValueError, match='store.billing: unknown key "currency"'):
        validate_store_block({'billing': {'plans': [], 'currency': 'usd'}})
    with pytest.raises(ValueError, match='store.billing.plans must be a list of plan objects'):
        validate_store_block({'billing': {'plans': [None]}})


def test_validate_normalises_billing_plans_like_the_app_listing():
    block = validate_store_block(
        {'billing': {'plans': [{'nickname': 'Pro', 'amountCents': '900', 'metadata': {'seats': 3}, 'extra': True}]}}
    )
    assert block['billing']['plans'] == [
        {
            'nickname': 'Pro',
            'amountCents': 900,
            'currency': 'usd',
            'interval': 'month',
            'metadata': {'seats': 3},
            'extra': True,
        }
    ]


def test_scan_finds_markdown_and_html_references_in_order_skipping_urls_anchors_and_code():
    md = '\n'.join(
        [
            '# Doc Brain',
            '![flow](assets/flow.png "The flow")',
            'See [the guide](docs/guide.md#setup) and [the site](https://example.com/x.png).',
            '<img src="assets/shot%201.png?v=2" alt="shot"> <IMG SRC=\'assets/b.gif\'>',
            '<img alt="see src=\'x.png\'" src="y.png"> <img width=40 src=bare.png>',
            '[mail](mailto:a@b.c) [data](data:image/png;base64,AAAA) [proto](//cdn/x.png) [anchor](#top)',
            '![again](assets/flow.png)',
            '`![code](assets/nope.png)`',
            '```',
            '[fenced](assets/nope2.png)',
            '```',
        ]
    )
    assert scan_readme_references(md) == [
        'assets/flow.png',
        'docs/guide.md',
        'assets/shot 1.png',
        'assets/b.gif',
        'y.png',
        'bare.png',
    ]


def test_scan_decodes_character_references_in_img_src_but_not_markdown_destinations():
    md = '<img src="assets/a&amp;b.png"> <img src=\'c&#x26;d.png\'> <img src=e&#38;f.png> <img src="q&quot;.png"> ![m](assets/a&amp;b.png)'
    assert scan_readme_references(md) == ['assets/a&b.png', 'c&d.png', 'e&f.png', 'q".png', 'assets/a&amp;b.png']
    # One table across the TS SDK, the pane and this scanner: a name outside the
    # five, or a legacy no-semicolon reference, stays as written.
    assert scan_readme_references('<img src="assets/a&copy;.png"> <img src="assets/chart&notes.png">') == [
        'assets/a&copy;.png',
        'assets/chart&notes.png',
    ]


def test_scan_takes_reference_definitions_angle_destinations_balanced_parentheses_and_skips_tilde_fences():
    md = '\n'.join(
        [
            '![Diagram][figure] and [the paper][ref]',
            '',
            '[figure]: assets/diagram.png',
            '[ref]: <https://example.com/paper.pdf> "Paper"',
            '[shot]: <assets/diagram one.png>',
            '![Two](<assets/plot two.png> "Two")',
            '![Plot](assets/plot(1).png)',
            '~~~markdown',
            '[Example](example.png)',
            '~~~',
        ]
    )
    assert scan_readme_references(md) == [
        'assets/diagram.png',
        'assets/diagram one.png',
        'assets/plot two.png',
        'assets/plot(1).png',
    ]


def test_store_files_resolve_against_the_readme_relative_to_the_pipe():
    files = pipe_store_files(
        {'readme': './docs/README.md', 'icon': 'icon.svg'}, '![a](../images/a.png) ![b](./b.png)', 'docs/README.md'
    )
    assert files == {'declared': ['docs/README.md', 'icon.svg'], 'referenced': ['images/a.png', 'docs/b.png']}
    assert pipe_store_files(None, None, None) == {'declared': [], 'referenced': []}


def test_scan_readme_references_handles_oversized_and_zero_padded_character_references():
    huge_dec = f'&#{"9" * 5000};'
    huge_hex = f'&#x{"f" * 5000};'
    assert _decode_attribute(f'{huge_dec}.png') == f'{huge_dec}.png'
    assert _decode_attribute(f'{huge_hex}.png') == f'{huge_hex}.png'
    assert _decode_attribute('&#00000065;&#x00000042;.png') == 'AB.png'
    assert _decode_attribute('&#0000;.png') == '&#0000;.png'
    assert scan_readme_references(f'<img src="a{huge_dec}.png"> <img src="&#00000065;.png">') == ['a&', 'A.png']


def test_pipe_store_files_deduplicates_in_linear_time():
    def build(count: int) -> str:
        return ' '.join(f'![i](a{i}.png)' for i in range(count))

    assert_linear_time(lambda md: pipe_store_files(None, md, 'docs/README.md'), build(2_500), build(10_000))


def test_scan_readme_references_handles_unclosed_delimiters_in_linear_time():
    assert scan_readme_references('<img alt="a > b" src="gt.png"> <img alt="a < b" src="lt.png">') == [
        'gt.png',
        'lt.png',
    ]
    assert scan_readme_references('[![badge](a.png)](https://example.com)') == ['a.png']

    def build(count: int):
        return (
            '<img ' * count,
            '<img ' * count + 'alt=">',
            '<img ' * count + "alt='>",
            '<img alt="x" ' * count,
            '[' * count,
            '[\n' * count,
            '[](' * count,
        )

    assert_linear_time(lambda samples: [scan_readme_references(s) for s in samples], build(5_000), build(20_000))


def test_pack_takes_the_pipe_declared_and_referenced_files_nothing_else_deterministically(tmp_path):
    folder = _folder(
        tmp_path,
        'docBrain',
        {
            'docBrain.pipe': _pipe_json(STORE),
            'README.md': '# Doc Brain\n![flow](assets/flow.png)\n<img src="assets/nested/deep.png">\n[guide](docs/guide.md)\n',
            'icon.svg': '<svg/>',
            'assets/flow.png': b'\x01\x02\x03',
            'assets/nested/deep.png': b'\x04',
            'docs/guide.md': '# Guide\n',
            'notes.txt': 'not packed',
            'assets/unused.png': b'\x05',
        },
    )
    packed = pack_pipe(os.path.join(folder, 'docBrain.pipe'))
    assert packed.pipeline['name'] == 'Doc Brain'
    assert packed.store['tagline'] == 'Reads documents'
    assert packed.warnings == []
    assert packed.files == [
        'docBrain.pipe',
        'README.md',
        'assets/flow.png',
        'assets/nested/deep.png',
        'docs/guide.md',
        'icon.svg',
    ]
    with zipfile.ZipFile(io.BytesIO(packed.data)) as zf:
        assert zf.namelist() == packed.files
    assert pack_pipe(os.path.join(folder, 'docBrain.pipe')).data == packed.data


def test_pack_keeps_a_long_integer_exactly_where_the_typescript_client_cannot(tmp_path):
    """Python reads the digits, so this packer needs no refusal where the TypeScript one has it.

    The TypeScript packer refuses a literal beyond 2^53 - 1 because JSON.parse returns it rounded,
    which would leave the zip's bytes and the dict beside it describing different pipelines. Here
    the dict carries the exact integer, so the two agree and there is nothing to refuse.
    """
    big = 9007199254740993  # 2**53 + 1: the first integer a binary64 float cannot hold
    folder = _folder(
        tmp_path,
        'bigId',
        {
            'bigId.pipe': json.dumps({'schema': 2, 'components': [], 'name': 'Big', 'revision': big, 'store': STORE}),
            'README.md': '# Big\n',
            'icon.svg': '<svg/>',
        },
    )

    packed = pack_pipe(os.path.join(folder, 'bigId.pipe'))

    assert packed.pipeline['revision'] == big
    assert isinstance(packed.pipeline['revision'], int)
    # And in the archive, read back as an entry rather than searched for in the zip's bytes:
    # the entries are deflated, so the digits are not in `packed.data` at all.
    with zipfile.ZipFile(io.BytesIO(packed.data)) as archive:
        assert str(big) in archive.read('bigId.pipe').decode('utf-8')


def test_pack_preserves_the_layout_of_a_nested_readme_climbing_to_a_sibling_folder(tmp_path):
    folder = _folder(
        tmp_path,
        'docBrain',
        {
            'docBrain.pipe': _pipe_json({'readme': 'docs/README.md'}),
            'docs/README.md': '![a](../images/a.png)',
            'images/a.png': b'\x01',
        },
    )
    packed = pack_pipe(os.path.join(folder, 'docBrain.pipe'))
    assert packed.files == ['docBrain.pipe', 'docs/README.md', 'images/a.png']
    # A block without an icon is the normal case: nothing to warn about
    assert packed.warnings == []


def test_two_pipes_in_one_folder_pack_independently_and_share_the_icon(tmp_path):
    folder = _folder(
        tmp_path,
        'shared',
        {
            'a.pipe': _pipe_json({'icon': 'icon.svg'}),
            'b.pipe': _pipe_json({'icon': 'icon.svg', 'readme': 'b.md'}),
            'b.md': '# B\n',
            'icon.svg': '<svg/>',
        },
    )
    a = pack_pipe(os.path.join(folder, 'a.pipe'))
    assert a.files == ['a.pipe', 'icon.svg']
    assert a.warnings == ['store.readme is not declared, so the listing has no page']
    assert pack_pipe(os.path.join(folder, 'b.pipe')).files == ['b.pipe', 'b.md', 'icon.svg']


def test_pack_adds_the_default_block_to_a_pipe_without_one_with_the_readme_beside_it(tmp_path):
    source = json.dumps({'schema': 2, 'components': [], 'project_id': 'bare'})
    folder = _folder(
        tmp_path,
        'bare',
        {
            'bare.pipe': source,
            'README.md': '# Bare\n![flow](assets/flow.png)\n',
            'assets/flow.png': b'\x01',
            'icon.svg': '<svg/>',
        },
    )
    packed = pack_pipe(os.path.join(folder, 'bare.pipe'))
    block = default_store_block()
    assert packed.store == block
    # The README and what it references are packed as for an authored block; no icon is
    assert packed.files == ['bare.pipe', 'README.md', 'assets/flow.png']
    assert packed.warnings == []
    # The zip's .pipe is the pipe plus the block as its last key: two-space JSON, a trailing newline
    with zipfile.ZipFile(io.BytesIO(packed.data)) as zf:
        entry = zf.read('bare.pipe').decode('utf-8')
    assert entry == json.dumps({'schema': 2, 'components': [], 'project_id': 'bare', 'store': block}, indent=2) + '\n'
    # The dict sent beside the zip is that pipe; only the dict has its display name filled (from the stem)
    assert 'name' not in json.loads(entry)
    assert packed.pipeline == {**json.loads(entry), 'name': 'bare'}
    # The file on disk is left as it is, and two packs are the same bytes
    with open(os.path.join(folder, 'bare.pipe'), encoding='utf-8') as handle:
        assert handle.read() == source
    assert pack_pipe(os.path.join(folder, 'bare.pipe')).data == packed.data


def test_pack_adds_the_default_block_without_a_readme_when_no_readme_sits_beside_the_pipe(tmp_path):
    folder = _folder(
        tmp_path,
        'lone',
        {'lone.pipe': json.dumps({'schema': 2, 'components': [], 'name': 'Lone'}), 'icon.svg': '<svg/>'},
    )
    packed = pack_pipe(os.path.join(folder, 'lone.pipe'))
    block = _default_block_without_readme()
    assert packed.store == block
    assert packed.files == ['lone.pipe']
    assert packed.warnings == ['store.readme is not declared, so the listing has no page']
    with zipfile.ZipFile(io.BytesIO(packed.data)) as zf:
        entry = json.loads(zf.read('lone.pipe').decode('utf-8'))
    assert entry == {'schema': 2, 'components': [], 'name': 'Lone', 'store': block}
    assert list(entry)[-1] == 'store'
    assert packed.pipeline == entry
    # A folder named README.md is not the file the block would name
    as_dir = _folder(
        tmp_path, 'dir', {'dir.pipe': json.dumps({'schema': 2, 'components': []}), 'README.md/notes.txt': 'x'}
    )
    assert pack_pipe(os.path.join(as_dir, 'dir.pipe')).store == block


def test_pack_writes_an_added_block_as_utf8_text_not_escapes(tmp_path):
    """The rewritten pipe keeps non-ASCII text as written (the TypeScript packer's JSON.stringify does)."""
    folder = _folder(tmp_path, 'utf', {'utf.pipe': json.dumps({'schema': 2, 'components': [], 'name': 'Café ☕'})})
    packed = pack_pipe(os.path.join(folder, 'utf.pipe'))
    with zipfile.ZipFile(io.BytesIO(packed.data)) as zf:
        raw = zf.read('utf.pipe')
    assert '"name": "Café ☕"'.encode('utf-8') in raw and raw.endswith(b'}\n')


def test_pack_keeps_a_pipe_that_has_a_store_block_as_its_bytes_on_disk(tmp_path):
    # Compact, oddly spaced JSON: an authored pipe is never re-serialized
    source = (
        '{"schema": 2, "components":[],  "project_id":"docBrain","name":"Doc Brain","store":{"tagline":"As written"}}'
    )
    folder = _folder(tmp_path, 'raw', {'raw.pipe': source, 'README.md': 'not declared, not packed'})
    packed = pack_pipe(os.path.join(folder, 'raw.pipe'))
    with zipfile.ZipFile(io.BytesIO(packed.data)) as zf:
        assert zf.read('raw.pipe') == source.encode('utf-8')
    assert packed.files == ['raw.pipe']
    assert packed.pipeline == json.loads(source)
    assert packed.store == {'tagline': 'As written'}


def test_pack_refuses_missing_declared_missing_referenced_and_upward_escape_by_name(tmp_path):
    declared = _folder(tmp_path, 'd1', {'d1.pipe': _pipe_json({'icon': 'logo.png'})})
    with pytest.raises(ValueError, match='logo.png does not exist beside the pipe'):
        pack_pipe(os.path.join(declared, 'd1.pipe'))
    referenced = _folder(
        tmp_path, 'd2', {'d2.pipe': _pipe_json({'readme': 'README.md'}), 'README.md': '![x](assets/missing.png)'}
    )
    with pytest.raises(ValueError, match='assets/missing.png does not exist'):
        pack_pipe(os.path.join(referenced, 'd2.pipe'))
    escape = _folder(
        tmp_path, 'd3', {'d3.pipe': _pipe_json({'readme': 'README.md'}), 'README.md': '![x](../secret.txt)'}
    )
    (tmp_path / 'pipelines' / 'secret.txt').write_text('not yours', encoding='utf-8')
    with pytest.raises(ValueError, match=r'\.\./secret.txt resolves outside'):
        pack_pipe(os.path.join(escape, 'd3.pipe'))
    # A sibling .pipe at the root would be a second artifact: the door takes exactly one
    sibling = _folder(
        tmp_path,
        'd4',
        {'d4.pipe': _pipe_json({'readme': 'README.md'}), 'README.md': '[other](other.pipe)', 'other.pipe': '{}'},
    )
    with pytest.raises(ValueError, match='other.pipe is another pipeline at the root'):
        pack_pipe(os.path.join(sibling, 'd4.pipe'))


def test_pack_refuses_a_symlink_whose_real_location_leaves_the_pipe_directory(tmp_path):
    secret = tmp_path / 'secret.txt'
    secret.write_text('not yours', encoding='utf-8')
    folder = _folder(tmp_path, 'link', {'link.pipe': _pipe_json({'readme': 'README.md'})})
    try:
        os.symlink(str(secret), os.path.join(folder, 'README.md'))
    except (OSError, NotImplementedError):
        pytest.skip('symlinks are not available to this process')
    with pytest.raises(ValueError, match='README.md resolves outside'):
        pack_pipe(os.path.join(folder, 'link.pipe'))


def test_pack_refuses_a_file_reached_through_a_directory_link_that_leaves_the_pipe_directory(tmp_path):
    """The same rule through a DIRECTORY link, which every account can make, so it is proved on Windows too."""
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'README.md').write_text('not yours', encoding='utf-8')
    folder = _folder(tmp_path, 'junction', {'junction.pipe': _pipe_json({'readme': 'out/README.md'})})
    link = os.path.join(folder, 'out')
    if os.name == 'nt':
        # A junction needs no privilege, unlike the symlink the case above needs; what the refusal
        # rests on is realpath, which resolves one. os.path.islink() does NOT answer True for a
        # junction, so a check written on that would have packed the file outside.
        import _winapi

        _winapi.CreateJunction(str(outside), link)
    else:
        os.symlink(str(outside), link, target_is_directory=True)
    with pytest.raises(ValueError, match='out/README.md resolves outside'):
        pack_pipe(os.path.join(folder, 'junction.pipe'))


def _readme_folder(tmp_path, folder: str, readme: bytes, *, declared: bool = True, files=None) -> str:
    """A pipe whose README holds these bytes, declared by its store block or found beside it; returns the pipe's path."""
    text = _pipe_json({'readme': 'README.md'} if declared else None)
    root = _folder(tmp_path, folder, {'p.pipe': text, 'README.md': readme, **(files or {})})
    return os.path.join(root, 'p.pipe')


def test_pack_reads_a_first_line_definition_behind_one_byte_order_mark(tmp_path):
    readme = b'\xef\xbb\xbf[logo]: assets/a.png\r\n\r\n![a][logo]\r\n'
    packed = pack_pipe(_readme_folder(tmp_path, 'mark', readme, files={'assets/a.png': b'1'}))
    assert packed.files == ['p.pipe', 'README.md', 'assets/a.png']
    # The README travels as it is on disk, mark included
    with zipfile.ZipFile(io.BytesIO(packed.data)) as zf:
        assert zf.read('README.md') == readme
    # A file it names and that is missing is refused by name, as without the mark
    with pytest.raises(ValueError, match='assets/a.png does not exist beside the pipe'):
        pack_pipe(_readme_folder(tmp_path, 'missing', readme))
    # Only one mark is no part of the text: after a second one the line defines nothing
    twice = _readme_folder(tmp_path, 'twice', b'\xef\xbb\xbf' + readme, files={'assets/a.png': b'1'})
    assert pack_pipe(twice).files == ['p.pipe', 'README.md']


@pytest.mark.parametrize('declared', [True, False])
@pytest.mark.parametrize(
    'readme',
    [
        'caf\u00e9 ![a](assets/\u00e9.png)'.encode('latin-1'),
        '\u201cquoted\u201d'.encode('cp1252'),
        '\ufeff![a](a.png)'.encode('utf-16-le'),
        '![a](a.png)'.encode('utf-16-be'),
        b'# Title\x00',
        b'cut short \xe2\x82',
        b'half a pair \xed\xa0\x80',
        b'overlong \xc0\xaf',
    ],
)
def test_pack_refuses_a_readme_that_is_not_utf8_by_name(tmp_path, readme, declared):
    with pytest.raises(ValueError) as refused:
        pack_pipe(_readme_folder(tmp_path, 'p', readme, declared=declared))
    # The TypeScript packer and the web editor say the same sentence
    assert str(refused.value) == 'README.md is not UTF-8 text: save it as UTF-8 and deploy again'


@pytest.mark.parametrize(
    'text', ['', 'caf\u00e9 \U0001f600', 'a \ufffd already in the text', 'end\x1a', 'a\rb\u2028c\u0085']
)
def test_pack_takes_any_utf8_readme_and_judges_no_other_file(tmp_path, text):
    readme = text.encode('utf-8') + b'\n\n[data](data.bin)'
    packed = pack_pipe(_readme_folder(tmp_path, 'p', readme, files={'data.bin': b'\xff\x00\xfe'}))
    assert packed.files == ['p.pipe', 'README.md', 'data.bin']
    with zipfile.ZipFile(io.BytesIO(packed.data)) as zf:
        assert zf.read('README.md') == readme
        assert zf.read('data.bin') == b'\xff\x00\xfe'


def test_pack_writes_the_pipe_first_then_code_point_order_with_fixed_dates(tmp_path):
    """The TypeScript packer's test holds the same list: one folder is one zip listing in both languages."""
    names = ['\U0001f600.png', '\uff5e.png', '\u00e9.png', 'b.png', 'B.png', 'a-1.png', 'a1.png', 'Z/z.png']
    readme = '\n'.join(f'![x]({name})' for name in names).encode('utf-8')
    path = _readme_folder(tmp_path, 'order', readme, files={name: b'1' for name in names})
    packed = pack_pipe(path)
    assert packed.files == [
        'p.pipe',
        'B.png',
        'README.md',
        'Z/z.png',
        'a-1.png',
        'a1.png',
        'b.png',
        '\u00e9.png',
        '\uff5e.png',
        '\U0001f600.png',
    ]
    with zipfile.ZipFile(io.BytesIO(packed.data)) as zf:
        assert zf.namelist() == packed.files
        assert {info.date_time for info in zf.infolist()} == {(1980, 1, 1, 0, 0, 0)}
    assert pack_pipe(path).data == packed.data


def test_a_declared_path_loses_the_spaces_the_server_strips(tmp_path):
    """The TypeScript packer's test holds the same cases: `str.strip()` takes U+001C and U+0085, never U+FEFF."""
    for pad in ['\x1c', '\x1d', '\x1e', '\x1f', '\x85', '\u3000', '\t']:
        assert validate_store_block({'readme': f'{pad}README.md{pad}', 'icon': f'icon.svg{pad}'}) == {
            'readme': 'README.md',
            'icon': 'icon.svg',
        }
        with pytest.raises(ValueError, match='store.readme must be a non-empty relative path'):
            validate_store_block({'readme': pad})
    assert validate_store_block({'readme': '\ufeffREADME.md'}) == {'readme': '\ufeffREADME.md'}
    # Inside the path they are part of the name
    assert validate_store_block({'readme': '\x85my\u3000 read me.md\x1c'}) == {'readme': 'my\u3000 read me.md'}


def test_pack_refuses_a_non_pipe_invalid_json_an_invalid_block_and_an_oversized_readme(tmp_path):
    folder = _folder(
        tmp_path,
        'bad',
        {
            'bad.json': '{}',
            'broken.pipe': '{',
            'block.pipe': _pipe_json({'mode': 'usage'}),
            'big.pipe': _pipe_json({'readme': 'big.md'}),
            'big.md': 'x' * (1024 * 1024 + 1),
        },
    )
    with pytest.raises(ValueError, match=r'is not a \.pipe file'):
        pack_pipe(os.path.join(folder, 'bad.json'))
    with pytest.raises(ValueError, match='not valid JSON'):
        pack_pipe(os.path.join(folder, 'broken.pipe'))
    with pytest.raises(ValueError, match='store.mode'):
        pack_pipe(os.path.join(folder, 'block.pipe'))
    with pytest.raises(ValueError, match='big.md exceeds'):
        pack_pipe(os.path.join(folder, 'big.pipe'))


def test_pack_enforces_bundle_file_count_and_unpacked_byte_caps(tmp_path):
    # Entry-count cap: 1998 assets + README.md + .pipe = 2000 (allowed); 1999 assets = 2001 (refused)
    assets_ok = [f'a/f{i:04d}.bin' for i in range(MAX_PIPE_BUNDLE_FILES - 2)]
    files_ok = {
        'ok.pipe': _pipe_json({'readme': 'README.md'}),
        'README.md': '\n'.join(f'![f]({rel})' for rel in assets_ok),
        **{rel: b'' for rel in assets_ok},
    }
    folder_ok = _folder(tmp_path, 'cap_files_ok', files_ok)
    assert len(pack_pipe(os.path.join(folder_ok, 'ok.pipe')).files) == MAX_PIPE_BUNDLE_FILES

    # Adding one more referenced asset pushes total entries to 2001
    extra = 'a/extra.bin'
    (tmp_path / 'pipelines' / 'cap_files_ok' / extra).write_bytes(b'')
    readme_path = tmp_path / 'pipelines' / 'cap_files_ok' / 'README.md'
    readme_path.write_text(readme_path.read_text(encoding='utf-8') + f'\n![f]({extra})', encoding='utf-8')
    with pytest.raises(ValueError, match=f'too many files \\(> {MAX_PIPE_BUNDLE_FILES}\\)'):
        pack_pipe(os.path.join(folder_ok, 'ok.pipe'))

    # Unpacked-byte cap: 10 x 10 MiB assets + .pipe + README.md exceeds 100 MiB (104,857,600 bytes)
    ten_mib = 10 * 1024 * 1024
    big_dir = tmp_path / 'pipelines' / 'cap_bytes'
    (big_dir / 'a').mkdir(parents=True)
    pipe_bytes = _pipe_json({'readme': 'README.md'}).encode('utf-8')
    (big_dir / 'big.pipe').write_bytes(pipe_bytes)
    names = [f'a/z{i}.bin' for i in range(10)]
    readme_bytes = '\n'.join(f'![f]({rel})' for rel in names).encode('utf-8')
    (big_dir / 'README.md').write_bytes(readme_bytes)
    for i, rel in enumerate(names):
        p = big_dir / rel
        with open(p, 'wb') as f:
            if i < 9:
                f.truncate(ten_mib)
            else:
                # Fit exact 100 MiB total first
                exact_last = MAX_PIPE_BUNDLE_BYTES - len(pipe_bytes) - len(readme_bytes) - 9 * ten_mib
                f.truncate(exact_last)
    packed_exact = pack_pipe(str(big_dir / 'big.pipe'))
    assert len(packed_exact.files) == 12

    # One byte past the 100 MiB unpacked cap is refused locally
    with open(big_dir / names[-1], 'ab') as f:
        f.write(b'\x00')
    with pytest.raises(ValueError, match=f'{MAX_PIPE_BUNDLE_BYTES}-byte unpacked limit'):
        pack_pipe(str(big_dir / 'big.pipe'))


@pytest.mark.parametrize(
    'rel,kind',
    [
        ('.env', r'is a \.env file'),
        ('.env.local', r'is a \.env file'),
        ('.envrc', r'is a \.env file'),
        ('sub/.env', r'is a \.env file'),
        ('.dev.vars', 'is a credentials file'),
    ],
)
def test_pack_refuses_readme_linked_env_and_credentials_files(tmp_path, rel, kind):
    folder = _folder(
        tmp_path,
        'env',
        {'env.pipe': _pipe_json({'readme': 'README.md'}), 'README.md': f'[cfg]({rel})', rel: 'SECRET=1'},
    )
    with pytest.raises(ValueError, match=kind):
        pack_pipe(os.path.join(folder, 'env.pipe'))


def test_pack_refuses_declared_and_symlinked_env_files_and_allows_example(tmp_path):
    for key in ('readme', 'icon'):
        folder = _folder(tmp_path, f'decl_{key}', {'p.pipe': _pipe_json({key: '.env'}), '.env': 'SECRET=1'})
        with pytest.raises(ValueError, match=r'\.env is a \.env file'):
            pack_pipe(os.path.join(folder, 'p.pipe'))

    example = _folder(
        tmp_path,
        'example',
        {'p.pipe': _pipe_json({'readme': 'README.md'}), 'README.md': '[tpl](.env.example)', '.env.example': 'KEY='},
    )
    assert '.env.example' in pack_pipe(os.path.join(example, 'p.pipe')).files

    sym = _folder(
        tmp_path,
        'sym',
        {'p.pipe': _pipe_json({'readme': 'README.md'}), 'README.md': '[n](notes.txt)', '.env': 'SECRET=1'},
    )
    try:
        os.symlink(os.path.join(sym, '.env'), os.path.join(sym, 'notes.txt'))
    except (OSError, NotImplementedError):
        pytest.skip('symlinks are not available to this process')
    with pytest.raises(ValueError, match=r'\.env is a \.env file'):
        pack_pipe(os.path.join(sym, 'p.pipe'))


def test_pack_refuses_token_bearing_npmrc_and_allows_token_free(tmp_path):
    token = _folder(
        tmp_path,
        'npmrc_token',
        {
            'p.pipe': _pipe_json({'readme': 'README.md'}),
            'README.md': '[rc](.npmrc)',
            '.npmrc': '//registry.npmjs.org/:_authToken=npm_old\n',
        },
    )
    with pytest.raises(ValueError, match=r'\.npmrc holds a registry credential'):
        pack_pipe(os.path.join(token, 'p.pipe'))

    clean = _folder(
        tmp_path,
        'npmrc_clean',
        {
            'p.pipe': _pipe_json({'readme': 'README.md'}),
            'README.md': '[rc](.npmrc)',
            '.npmrc': 'registry=https://registry.npmjs.org/\n//registry.npmjs.org/:_authToken=${NPM_TOKEN}\n',
        },
    )
    assert '.npmrc' in pack_pipe(os.path.join(clean, 'p.pipe')).files

    sym = _folder(
        tmp_path,
        'npmrc_sym',
        {
            'p.pipe': _pipe_json({'readme': 'README.md'}),
            'README.md': '[n](notes.txt)',
            '.npmrc': '//registry.npmjs.org/:_authToken=npm_old\n',
        },
    )
    try:
        os.symlink(os.path.join(sym, '.npmrc'), os.path.join(sym, 'notes.txt'))
    except (OSError, NotImplementedError):
        pytest.skip('symlinks are not available to this process')
    with pytest.raises(ValueError, match=r'\.npmrc holds a registry credential'):
        pack_pipe(os.path.join(sym, 'p.pipe'))


def test_scaffold_writes_the_pipe_with_the_default_block_a_readme_and_assets_and_no_icon(tmp_path):
    created = scaffold_pipe(str(tmp_path), 'ingest', name='Document ingest')
    assert created == {
        'folder': 'pipelines/ingest',
        'pipePath': 'pipelines/ingest/ingest.pipe',
        'files': ['pipelines/ingest/ingest.pipe', 'pipelines/ingest/README.md'],
    }
    pipe = json.loads((tmp_path / 'pipelines' / 'ingest' / 'ingest.pipe').read_text(encoding='utf-8'))
    assert pipe == {
        'components': [],
        'schema': 2,
        'project_id': 'ingest',
        'name': 'Document ingest',
        'description': '',
        'store': default_store_block(),
    }
    # No icon: the block names none and the folder holds none
    assert 'icon' not in pipe['store']
    assert sorted(os.listdir(tmp_path / 'pipelines' / 'ingest')) == ['README.md', 'assets', 'ingest.pipe']
    readme = (tmp_path / 'pipelines' / 'ingest' / 'README.md').read_text(encoding='utf-8')
    assert readme.startswith('# Document ingest\n') and 'store listing' in readme
    assert (tmp_path / 'pipelines' / 'ingest' / 'assets').is_dir()
    # The scaffold packs as-is: the block's declared file resolves
    packed = pack_pipe(str(tmp_path / created['pipePath']))
    assert packed.files == ['ingest.pipe', 'README.md']
    assert packed.warnings == []


def test_scaffold_writes_a_non_ascii_name_as_typed(tmp_path):
    """The TypeScript scaffold writes "Café" as typed, not escaped to "Caf\\u00e9"."""
    created = scaffold_pipe(str(tmp_path), 'ingest', name='Café')
    assert '\n  "name": "Café",\n' in (tmp_path / created['pipePath']).read_text(encoding='utf-8')


def test_scaffold_refuses_an_invalid_id_and_an_existing_pipe_and_honours_dir(tmp_path):
    with pytest.raises(ValueError, match='invalid'):
        scaffold_pipe(str(tmp_path), 'acme.ingest')
    scaffold_pipe(str(tmp_path), 'ingest')
    with pytest.raises(ValueError, match='already exists'):
        scaffold_pipe(str(tmp_path), 'ingest')
    assert scaffold_pipe(str(tmp_path), 'ingest', dir='flows')['pipePath'] == 'flows/ingest/ingest.pipe'


def test_scaffold_never_replaces_an_existing_asset_and_stays_inside_the_workspace(tmp_path):
    """An existing README beside a new pipe is kept (two pipes may share a folder); a dir outside the workspace is refused."""
    folder = tmp_path / 'pipelines' / 'shared'
    folder.mkdir(parents=True)
    (folder / 'README.md').write_text('# Mine\n', encoding='utf-8')
    with pytest.raises(ValueError, match='"pipelines/shared/README.md" already exists'):
        scaffold_pipe(str(tmp_path), 'shared')
    assert (folder / 'README.md').read_text(encoding='utf-8') == '# Mine\n'
    assert not (folder / 'shared.pipe').exists()
    # An icon already in the folder is no output of the scaffold: it is left as it is
    branded = tmp_path / 'pipelines' / 'branded'
    branded.mkdir(parents=True)
    (branded / 'icon.svg').write_text('<svg id="mine"/>', encoding='utf-8')
    assert scaffold_pipe(str(tmp_path), 'branded')['files'] == [
        'pipelines/branded/branded.pipe',
        'pipelines/branded/README.md',
    ]
    assert (branded / 'icon.svg').read_text(encoding='utf-8') == '<svg id="mine"/>'
    with pytest.raises(ValueError, match='must resolve to a folder inside the workspace'):
        scaffold_pipe(str(tmp_path / 'ws'), 'ingest', dir='../outside')
    assert not (tmp_path / 'outside').exists()


@pytest.mark.parametrize('version', ['1.0.0', '0.3.12', '2.0.0-beta.1', '1.0.0-rc-1.0', '10.20.30-0a'])
def test_a_store_version_is_major_minor_patch_with_an_optional_tag(version):
    assert validate_store_block({'version': version})['version'] == version


@pytest.mark.parametrize(
    'version',
    [
        '1',
        '1.0',
        'v1.0.0',
        '1.0.0.0',
        '',
        7,
        None,
        '1.0.0\n',
        '\u0661.\u0662.\u0663',
        '01.0.0',
        '1.0.0-alpha..1',
        '1.0.0-01',
        '1.0.0-',
    ],
)
def test_any_other_store_version_is_refused(version):
    with pytest.raises(ValueError, match='store.version must be a version'):
        validate_store_block({'version': version})


def test_pipe_store_files_preserves_opposite_quote_titles_and_escaped_brackets():
    readme = '![x](chart.png "Bob\'s chart")\n![y](plot.png \'say "hi"\')\n![d][a\\[b]\n\n[a\\[b]: diagram.png\n'
    found = pipe_store_files({'version': '1.0.0', 'readme': 'README.md'}, readme, 'README.md')
    assert set(found['referenced']) == {'chart.png', 'plot.png', 'diagram.png'}
