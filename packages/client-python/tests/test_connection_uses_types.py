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

"""
What a version uses, as the SDK types it.

Every answer that describes a version carries ``uses``, one ``ConnectionUse``
per node that takes a connection; a publish to an audience answers
``unavailable`` too. The TypeScript SDK types the same members.
"""

import typing

import rocketride.types as types


def _members(typed: type) -> set:
    """The members a TypedDict declares, its bases' included."""
    return set(typing.get_type_hints(typed))


def test_a_connection_use_is_typed_with_the_members_the_server_records():
    use = getattr(types, 'ConnectionUse', None)

    assert use is not None
    assert _members(use) == {
        'node',
        'title',
        'provider',
        'type',
        'label',
        'name',
        'settings',
        'platformNode',
        'pipe',
    }
    # An app's entry names its pipeline file; a pipeline version's does not
    assert use.__optional_keys__ == frozenset({'pipe'})


def test_every_answer_that_describes_a_version_types_uses():
    for typed in (types.DeployArtifact, types.Deployment, types.AppManifestEntry):
        assert 'uses' in _members(typed), typed.__name__


def test_a_publish_types_what_the_audience_lacks():
    assert 'unavailable' in _members(types.Deployment)
    assert 'unavailable' in _members(types.PublishResult)


#: The reasons a start refuses a node with, that an audience's lack is given by.
REASONS = ('no_connection_name', 'name_not_found', 'connection_disabled', 'sign_in_needed', 'admin_consent_needed')


def test_each_use_an_audience_lacks_says_why():
    lacking = getattr(types, 'UnavailableUse', None)

    assert lacking is not None
    assert _members(lacking) == _members(types.ConnectionUse) | {'reason'}
    assert typing.get_args(typing.get_type_hints(lacking)['reason']) == REASONS
    # Every answer that lists what an audience lacks lists these
    for typed in (types.Deployment, types.PublishResult):
        assert typing.get_type_hints(typed)['unavailable'] == list[lacking], typed.__name__


def test_the_check_before_a_publish_answers_what_the_publish_answers():
    answer = getattr(types, 'PublicationUses', None)

    assert answer is not None
    hints = typing.get_type_hints(answer)
    assert (hints['uses'], hints['unavailable']) == (list[types.ConnectionUse], list[types.UnavailableUse])
    assert answer.__optional_keys__ == frozenset({'uses', 'unavailable'})
