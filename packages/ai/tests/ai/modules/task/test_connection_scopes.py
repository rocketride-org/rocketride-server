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

"""Unit tests for connection_scopes: a scoped setting's kind, the union across services, and a map's save check."""

from __future__ import annotations

import pytest

from ai.modules.task import connection_scopes
from ai.modules.task.connection_scopes import (
    CHOICE,
    NUMBER,
    TEXT,
    ScopeChoice,
    ScopeSetting,
    described,
    entry_settings,
    merged,
    scopes_problem,
    setting_of,
    starting_scopes,
)


def _schema(*leaves):
    return {'properties': list(leaves), 'params': []}


#: A selector's model leaf, as the engine resolves one (branch titles, one deprecated)
MODEL = {
    'name': 'model',
    'path': 'model',
    'title': 'Model',
    'type': 'string',
    'enum': {
        'claude-haiku-4-5': {'title': 'Claude Haiku 4.5'},
        'claude-3-haiku': {'title': 'Claude 3 Haiku', 'deprecated': True},
    },
}


def test_a_selector_is_a_choice_with_each_branch_tagged_by_its_service():
    setting = setting_of('model', _schema(MODEL), 'rocketride.llm_anthropic', 'Anthropic')

    assert setting.kind == CHOICE and setting.title == 'Model'
    assert setting.choices == (
        ScopeChoice('claude-haiku-4-5', 'Claude Haiku 4.5', 'rocketride.llm_anthropic', 'Anthropic'),
        ScopeChoice('claude-3-haiku', 'Claude 3 Haiku', 'rocketride.llm_anthropic', 'Anthropic', True),
    )


@pytest.mark.parametrize(
    ('leaf', 'kind'),
    [
        ({'name': 'tier', 'path': 'tier', 'type': 'string', 'enum': ['a', ['b', 'Bee']]}, CHOICE),
        ({'name': 'tier', 'path': 'tier', 'type': 'array', 'item': {'type': 'string', 'enum': ['a', 'b']}}, CHOICE),
        ({'name': 'tier', 'path': 'tier', 'type': 'integer', 'minimum': 1, 'maximum': 8}, NUMBER),
        ({'name': 'tier', 'path': 'tier', 'type': 'integer', 'minimum': 1}, TEXT),
        ({'name': 'tier', 'path': 'tier', 'type': 'string'}, TEXT),
        ({'name': 'tier', 'path': 'tier', 'type': 'array', 'item': {'type': 'string'}}, TEXT),
    ],
    ids=['enum-list', 'array-of-enum', 'number-range', 'number-no-max', 'text', 'array-of-text'],
)
def test_how_a_setting_is_declared_decides_its_kind(leaf, kind):
    assert setting_of('tier', _schema(leaf)).kind == kind


def test_the_choices_of_one_setting_across_services_of_a_type_are_their_union_each_tagged():
    chat = ScopeSetting('model', CHOICE, 'Model', (ScopeChoice('gpt-4o', 'GPT-4o', 'llm_openai', 'OpenAI'),))
    vision = ScopeSetting(
        'model',
        CHOICE,
        'Model',
        (
            ScopeChoice('gpt-4o', 'GPT-4o', 'vision_openai', 'OpenAI Vision'),
            ScopeChoice('gpt-4o-mini', 'GPT-4o mini', 'vision_openai', 'OpenAI Vision'),
        ),
    )

    (setting,) = merged([chat, vision])

    assert [(choice.value, choice.service) for choice in setting.choices] == [
        ('gpt-4o', 'llm_openai'),
        ('gpt-4o', 'vision_openai'),
        ('gpt-4o-mini', 'vision_openai'),
    ]
    assert described([setting])[0]['choices'][0] == {
        'value': 'gpt-4o',
        'title': 'GPT-4o',
        'service': 'llm_openai',
        'serviceTitle': 'OpenAI',
    }


def test_each_choice_carries_the_kind_of_node_its_service_is_from_the_catalogs_class_type():
    """``serviceKind``: the first word of the service's ``classType``, so a screen can name a group by what it does."""
    entry = {
        **_schema(MODEL),
        'title': 'OpenAI (Embedding)',
        'classType': ['embedding'],
        'credentials': {'type': 'openai', 'scopes': [{'field': 'model'}]},
    }
    _, (setting,) = entry_settings('embedding_openai', entry)
    shown = described([setting])[0]['choices']

    assert [choice.get('serviceKind') for choice in shown] == ['embedding', 'embedding']
    # A service whose entry names no class carries no kind
    _, (plain,) = entry_settings('x', {**entry, 'classType': []})
    assert all('serviceKind' not in choice for choice in described([plain])[0]['choices'])


def test_a_service_entry_names_its_type_and_the_settings_its_block_scopes():
    entry = {
        **_schema(MODEL),
        'title': 'Anthropic',
        'credentials': {'type': 'anthropic', 'scopes': [{'field': 'model'}]},
    }

    kind, settings = entry_settings('rocketride.llm_anthropic', entry)

    assert kind == 'anthropic' and [setting.field for setting in settings] == ['model']
    assert entry_settings('x', {'properties': []}) == (None, [])


def test_a_scope_that_declares_a_title_names_its_setting_by_it_and_one_that_does_not_by_the_settings_own():
    """One type serving several products (Google: Gmail, Drive...) titles each product's setting on its scope."""
    access = {
        'name': 'gmailAccess',
        'path': 'gmailAccess',
        'title': 'Access level',
        'type': 'string',
        'enum': [['readonly', 'Read-only']],
    }
    entry = {
        **_schema(access),
        'title': 'Gmail',
        'credentials': {'type': 'google', 'scopes': [{'field': 'gmailAccess', 'title': 'Gmail access'}]},
    }

    _, (titled,) = entry_settings('rocketride.tool_gmail', entry)
    _, (plain,) = entry_settings(
        'rocketride.tool_gmail', {**entry, 'credentials': {'type': 'google', 'scopes': [{'field': 'gmailAccess'}]}}
    )

    assert described([titled])[0]['title'] == 'Gmail access'
    assert described([plain])[0]['title'] == 'Access level'


def test_each_product_of_the_google_and_microsoft_sign_ins_names_its_setting():
    """The services as shipped: five products on one type, each block titled by its product, never five "Access level"."""
    import json
    import re
    from pathlib import Path

    nodes = Path(__file__).resolve().parents[6] / 'nodes' / 'src' / 'nodes'
    expected = {
        ('tool_google_workspace', 'gmail'): 'Gmail access',
        ('tool_google_workspace', 'drive'): 'Google Drive access',
        ('tool_google_workspace', 'sheets'): 'Google Sheets access',
        ('tool_google_workspace', 'docs'): 'Google Docs access',
        ('tool_google_workspace', 'calendar'): 'Google Calendar access',
        ('tool_microsoft_365', 'outlook_mail'): 'Outlook Mail access',
        ('tool_microsoft_365', 'outlook_calendar'): 'Outlook Calendar access',
        ('tool_microsoft_365', 'onedrive'): 'OneDrive access',
        ('tool_microsoft_365', 'excel'): 'Excel access',
        ('tool_microsoft_365', 'word'): 'Word access',
    }
    for (folder, product), title in expected.items():
        text = (nodes / folder / f'services.{product}.json').read_text(encoding='utf-8')
        # The files hold // comments on their own lines; the block is plain JSON
        block = json.loads(re.search(r'"scopes":\s*(\[[^\]]*\])', text).group(1))
        assert [scope.get('title') for scope in block] == [title], f'{folder}/services.{product}.json'


def test_a_new_connection_starts_allowing_every_choice_every_text_value_and_the_whole_range():
    settings = [
        ScopeSetting('model', CHOICE, 'Model'),
        ScopeSetting('database', TEXT, 'Database'),
        ScopeSetting('bucket', TEXT, 'Bucket', segment=True),
        ScopeSetting('size', NUMBER, 'Size', min=1, max=8),
    ]
    starting = starting_scopes(settings)

    assert starting == {'model': '*', 'database': ['*'], 'bucket': ['*'], 'size': {'min': 1, 'max': 8}}
    # The starting map is one the save check takes
    assert scopes_problem('gemini', starting, settings) is None


SETTINGS = [
    ScopeSetting(
        'model',
        CHOICE,
        'Model',
        (ScopeChoice('models/gemini-2.5-pro', 'Gemini 2.5 Pro', 'llm_gemini', 'Gemini'),),
    ),
    ScopeSetting('database', TEXT, 'Database', segment=True),
    ScopeSetting('size', NUMBER, 'Size', min=1, max=8),
]


@pytest.mark.parametrize(
    'scopes',
    [
        {'model': ['models/gemini-2.5-pro']},
        {'model': '*'},
        {'database': ['sales', 'logs-*']},
        {'size': {'min': 2, 'max': 4}},
        {},
    ],
    ids=['a-choice-holding-a-slash', 'all', 'text-and-pattern', 'range-within', 'nothing'],
)
def test_a_map_the_types_services_declare_is_saved(scopes):
    assert scopes_problem('gemini', scopes, SETTINGS) is None


@pytest.mark.parametrize(
    ('scopes', 'field', 'words'),
    [
        ({'model': ['gemini-9']}, 'scopes.model', '"gemini-9" is no choice of Model'),
        ({'database': ['a/b']}, 'scopes.database', 'scopes.database holds a name no connection can reach'),
        ({'database': ['logs-[']}, 'scopes.database', 'scopes.database holds a pattern that is not one'),
        ({'database': '*'}, 'scopes.database', 'Database is text'),
        ({'size': {'min': 0, 'max': 4}}, 'scopes.size', 'Size runs from 1 to 8'),
        ({'size': ['1']}, 'scopes.size', 'Size is a number'),
        ({'model': {'min': 1, 'max': 2}}, 'scopes.model', 'Model is a choice'),
        ({'tenant': ['acme']}, 'scopes.tenant', 'no gemini node lets a connection narrow "tenant"'),
        ({'database': [f'd{i}' for i in range(257)]}, 'scopes', 'scopes.database: a setting allows at most 256'),
        (['write'], 'scopes', 'scopes is an object'),
    ],
    ids=[
        'unknown-choice',
        'text-with-a-slash',
        'broken-pattern',
        'text-all',
        'range-beyond',
        'number-as-list',
        'choice-as-range',
        'unknown-setting',
        'over-256',
        'flat-list',
    ],
)
def test_a_map_that_does_not_fit_the_types_settings_is_refused_naming_the_setting(scopes, field, words):
    found, message = scopes_problem('gemini', scopes, SETTINGS)
    assert found == field and message.startswith(words)


def test_a_text_value_holding_a_slash_is_saved_unless_a_service_says_the_setting_is_a_path_segment():
    model = ScopeSetting('model', TEXT, 'Model')
    bucket = ScopeSetting('bucket', TEXT, 'Bucket', segment=True)

    assert scopes_problem('openai_api', {'model': ['meta-llama/llama-3-70b', 'meta-llama/*']}, [model]) is None
    field, message = scopes_problem('gcs', {'bucket': ['a/b']}, [bucket])
    assert field == 'scopes.bucket' and 'holds a name no connection can reach' in message
    # One service declaring the setting a segment makes it one for the type
    (merged_bucket,) = merged([ScopeSetting('bucket', TEXT, 'Bucket'), bucket])
    assert merged_bucket.segment is True
    assert setting_of('bucket', _schema({'name': 'bucket', 'path': 'bucket', 'type': 'string'}), segment=True).segment


def test_a_text_setting_declared_one_path_segment_says_so_in_its_description():
    shown = described([ScopeSetting('bucket', TEXT, 'Bucket', segment=True), ScopeSetting('model', TEXT, 'Model')])

    assert [entry.get('segment') for entry in shown] == [True, None]


#: A selector's model leaf with a branch that takes a typed value: its properties hold a required free-text field,
#: as the engine resolves a model selector's branch for an id the list does not hold
TYPED_MODEL = {
    **MODEL,
    'enum': {
        **MODEL['enum'],
        'custom': {
            'title': 'Custom model',
            'properties': [
                {'name': 'customModel', 'path': 'custom.customModel', 'type': 'string', 'required': True},
                {'name': 'modelTotalTokens', 'path': 'custom.modelTotalTokens', 'type': 'number', 'minimum': 1},
            ],
        },
    },
}


def test_a_selectors_branch_that_takes_a_typed_value_is_no_choice_and_marks_the_setting_typed():
    (shown,) = described([setting_of('model', _schema(TYPED_MODEL), 'rocketride.llm_anthropic', 'Anthropic')])

    assert ([choice['value'] for choice in shown['choices']], shown.get('typed')) == (
        ['claude-haiku-4-5', 'claude-3-haiku'],
        True,
    )


def test_a_branch_whose_fields_are_constants_or_choices_stays_a_choice():
    voice = {'name': 'voice', 'path': 'arcana.voice', 'type': 'string', 'required': True, 'enum': [['astra', 'Astra']]}
    leaf = {
        **MODEL,
        'enum': {
            'arcana': {'title': 'Arcana', 'properties': [voice]},
            'mist': {'title': 'Mist', 'properties': [{'name': 'tokens', 'type': 'constant', 'default': 8}]},
        },
    }

    (shown,) = described([setting_of('model', _schema(leaf))])

    assert ([choice['value'] for choice in shown['choices']], shown.get('typed')) == (['arcana', 'mist'], None)


def test_a_type_is_typed_when_any_of_its_services_takes_a_typed_value():
    plain = setting_of('model', _schema(MODEL), 'vision_anthropic', 'Anthropic Vision')
    typed = setting_of('model', _schema(TYPED_MODEL), 'rocketride.llm_anthropic', 'Anthropic')

    assert [described(merged(order))[0].get('typed') for order in ([plain, typed], [typed, plain])] == [True, True]


def test_a_connection_cannot_list_a_typed_branch_as_a_way_to_allow_typed_values():
    typed = setting_of('model', _schema(TYPED_MODEL), 'rocketride.llm_anthropic', 'Anthropic')

    assert scopes_problem('anthropic', {'model': ['custom']}, [typed]) == (
        'scopes.model',
        '"custom" is no choice of Model',
    )
    assert scopes_problem('anthropic', {'model': '*'}, [typed]) is None


def test_the_start_judges_a_typed_branch_by_the_value_typed_as_the_node_does():
    """The node checks the id typed for the branch at every call, so the start compares that id, never the branch."""
    from ai.modules.task.task_credentials import CredentialDecl, ScopeField, node_scopes, not_allowed

    decl = CredentialDecl('anthropic', (ScopeField('model', CHOICE),))
    custom = node_scopes(decl, {'model': 'custom', 'customModel': 'my-own-model'}, 'llm_1', _schema(TYPED_MODEL))

    assert [not_allowed(allowed, custom) for allowed in ({'model': ['custom']}, {'model': ['my-own-model']})] == [
        [{'field': 'model', 'value': 'my-own-model'}],
        [],
    ]
    assert not_allowed({'model': '*'}, custom) == []


async def test_the_settings_of_each_type_are_read_from_every_scoped_service_the_caller_is_served(monkeypatch):
    from ai.modules.task import services_catalog

    entries = {
        'llm_openai': {
            **_schema({**MODEL, 'enum': {'gpt-4o': {'title': 'GPT-4o'}}}),
            'title': 'OpenAI',
            'credentials': {'type': 'openai', 'scopes': [{'field': 'model'}]},
        },
        'embedding_openai': {
            **_schema({**MODEL, 'enum': {'text-embedding-3-small': {'title': 'Small'}}}),
            'title': 'OpenAI Embedding',
            'credentials': {'type': 'openai', 'scopes': [{'field': 'model'}]},
        },
        'tool_http': {'properties': [], 'title': 'HTTP'},
    }

    async def summary(account_info):
        return {
            'services': {
                name: {'credentials': entry['credentials']} if 'credentials' in entry else {}
                for name, entry in entries.items()
            }
        }

    async def service(name, account_info):
        return entries[name]

    monkeypatch.setattr(services_catalog, 'get_summary', summary)
    monkeypatch.setattr(services_catalog, 'get_service', service)

    found = await connection_scopes.scope_settings(None)

    assert list(found) == ['openai']
    assert [(choice.value, choice.service) for choice in found['openai'][0].choices] == [
        ('text-embedding-3-small', 'embedding_openai'),
        ('gpt-4o', 'llm_openai'),
    ]
