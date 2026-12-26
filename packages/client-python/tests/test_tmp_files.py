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

"""The layout of ``.tmp``: the MIME-to-extension table, the extension a file's own name may give,
and the name form of a new file.

The fixture ``fixtures/tmp_files.json`` is the one the TypeScript tests (``tmp-files.test.ts``)
read, so the two SDKs cannot drift apart on the table (entry for entry, in order) or on the
names they write.
"""

import json
import os
import re

import pytest

from rocketride.mixins.chat import MEDIA_EXTENSIONS, file_extension, media_extension, tmp_file_name

FIXTURES = os.path.join(os.path.dirname(__file__), 'fixtures')
with open(os.path.join(FIXTURES, 'tmp_files.json'), encoding='utf-8') as _file:
    FIXTURE = json.load(_file)


def test_the_table_is_the_shared_one_entry_for_entry_and_in_order():
    assert list(MEDIA_EXTENSIONS.items()) == list(FIXTURE['mediaExtensions'].items())


@pytest.mark.parametrize('case', FIXTURE['fileExtensions'], ids=lambda case: case['name'] or 'empty')
def test_a_file_name_gives_only_a_safe_extension(case):
    assert file_extension(case['name']) == case['extension']


def test_no_name_gives_no_extension():
    assert file_extension(None) == ''


@pytest.mark.parametrize('case', FIXTURE['mediaFileNames'], ids=lambda case: f'{case["mimeType"]}|{case["fileName"]}')
def test_a_media_file_is_named_by_its_type_then_its_own_name(case):
    assert media_extension(case['mimeType'], case['fileName']) == case['extension']


def test_a_new_file_is_named_in_the_shared_form_directly_in_the_folder():
    name = tmp_file_name('video/x-matroska')

    assert re.fullmatch(FIXTURE['nameForm'], name)
    assert '/' not in name and '\\' not in name
    assert name.endswith('.mkv')


def test_every_new_file_has_its_own_name():
    assert len({tmp_file_name('image/png') for _ in range(50)}) == 50
