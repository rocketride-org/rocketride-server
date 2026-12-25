# =============================================================================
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

"""The resolver matrix for ``rocketlib.config.resolveConfig`` and ``ConfigView`` (plan §14 Step 2)."""

from __future__ import annotations

import copy
import itertools
import re

import pytest
from rocketlib.config import CREDENTIAL_KEY, ConfigError, ConfigView, NodeInfo, resolveConfig

from tests.rocketlib.schemas import (
    CAP_GPU,
    EXCLUSIVE,
    DEPTH_ESTIMATE,
    DETECTOR,
    GOOGLE_WORKSPACE,
    PATTERNED,
    QDRANT,
)

# ==== Defaults and selectors =================================================


class TestDefaults:
    """Defaults come from the resolved schema and are never written back."""

    def test_defaults_from_schema(self):
        view = resolveConfig(GOOGLE_WORKSPACE, {'service': {'adminEmail': 'admin@example.com'}})
        assert view.authType == 'service'
        assert view.customerId == 'my_customer'
        assert view.access == 'readonly'
        assert view.type == 'tool_google_workspace'

    def test_defaults_never_written_back(self):
        stored = {'service': {'adminEmail': 'admin@example.com'}}
        before = copy.deepcopy(stored)
        view = resolveConfig(GOOGLE_WORKSPACE, stored)
        assert view.customerId == 'my_customer'
        assert stored == before

    def test_undeclared_default_is_none_not_missing(self):
        view = resolveConfig(GOOGLE_WORKSPACE, {'service': {'adminEmail': 'a@b.c'}})
        assert view.serviceKey is None
        assert 'serviceKey' in view

    def test_stored_non_none_wins_over_default(self):
        view = resolveConfig(QDRANT, {'score': 0.25, 'collection': None})
        assert view.score == 0.25
        assert view.collection == 'documents'

    def test_constant_resolves_to_its_default(self):
        view = resolveConfig(QDRANT, {'type': 'anything-the-editor-wrote'})
        assert view.type == 'store_qdrant'

    def test_editor_owned_name_is_tolerated(self):
        view = resolveConfig(QDRANT, {'name': 'My store'})
        assert 'name' not in view

    def test_a_block_an_older_engine_wrote_is_ignored_not_refused(self):
        # The engine no longer seals a pipeline's secrets, but a STORED
        # pipeline may still carry the section an older one wrote at its
        # config root, beside the plain values. Such a pipeline must still
        # load: the resolver skips the key instead of refusing the node with
        # 'unknown config key', which would be a node that worked yesterday
        # refusing today over something nothing reads
        stored = {'mode': 'cloud', 'secureParameters': {'secure': ['cloud.apikey.key'], 'token': 'blob'}}
        view = resolveConfig(QDRANT, stored)
        assert 'secureParameters' not in view

        # The ordinary case after the sealing: the block beside a plain value,
        # and the value is what the node is given
        beside = {
            'mode': 'cloud',
            'cloud': {'apikey': {'key': 'k-in-the-open'}},
            'secureParameters': {'secure': ['cloud.apikey.key'], 'token': 'blob'},
        }
        # Read by its DECLARED key, which is the leaf name: the view is
        # addressed by what the node declares ('key'), never by the stored
        # path the sealed block happens to list ('cloud.apikey.key')
        served = resolveConfig(QDRANT, beside)
        assert served.key == 'k-in-the-open'
        assert 'secureParameters' not in served
        with pytest.raises(ConfigError, match='unknown config key "cloud.secureParameters"'):
            resolveConfig(QDRANT, {'mode': 'cloud', 'cloud': {'secureParameters': {}}})

    def test_the_servers_credential_key_is_tolerated_at_the_root_only(self):
        # The server writes a credentialed node's resolved value at the config
        # root (egress proxy plan §4); it is no setting, so the view never
        # serves it, and the key anywhere else is an unknown key as before
        credential = {'node': 'store_1', 'control': '=control/' + '0' * 32, 'url': 'http://127.0.0.1:7480/h/qdrant'}
        view = resolveConfig(QDRANT, {'score': 0.25, CREDENTIAL_KEY: credential})
        assert CREDENTIAL_KEY not in view and view.score == 0.25
        with pytest.raises(ConfigError, match=f'unknown config key "cloud.{CREDENTIAL_KEY}"'):
            resolveConfig(QDRANT, {'mode': 'cloud', 'cloud': {CREDENTIAL_KEY: credential}})

    @pytest.mark.parametrize(
        'declared',
        [
            {'name': CREDENTIAL_KEY, 'path': CREDENTIAL_KEY, 'type': 'string'},
            {
                'name': CREDENTIAL_KEY,
                'properties': [{'name': 'host', 'path': f'{CREDENTIAL_KEY}.host', 'type': 'string'}],
            },
            {
                'name': 'auth',
                'path': 'auth',
                'type': 'string',
                'default': 'none',
                'enum': {'none': {'properties': []}, CREDENTIAL_KEY: {'properties': []}},
            },
        ],
        ids=['a root setting', 'a root group', 'a root branch'],
    )
    def test_a_services_json_declaring_the_servers_credential_key_at_the_root_is_refused(self, declared):
        # The server writes its value under that root key, so a setting there
        # would read the server's mapping; refused at load, naming the service,
        # whatever the stored values
        schema = copy.deepcopy(QDRANT)
        schema['properties'].append(declared)
        for stored in ({}, {'score': 0.25}):
            with pytest.raises(ConfigError, match=rf'Qdrant declares "{CREDENTIAL_KEY}" at the root.*server'):
                resolveConfig(schema, stored)

    def test_a_root_branch_whose_name_only_starts_with_the_credential_key_is_the_nodes_own(self):
        # "credential.v1" is one declared segment, not a "credential" block,
        # although its leaf's path splits into a "credential" prefix; the
        # server's value at the root is still its own, never walked as that prefix
        branch = f'{CREDENTIAL_KEY}.v1'
        schema = copy.deepcopy(QDRANT)
        schema['properties'].append(
            {
                'name': 'api',
                'path': 'api',
                'type': 'string',
                'default': 'none',
                'enum': {
                    'none': {'properties': []},
                    branch: {'properties': [{'name': 'endpoint', 'path': f'{branch}.endpoint', 'type': 'string'}]},
                },
            }
        )
        credential = {'node': 'store_1', 'control': '=control/' + '0' * 32, 'url': 'http://127.0.0.1:7480/h/qdrant'}
        for stored in ({}, {CREDENTIAL_KEY: credential}):
            view = resolveConfig(schema, {'api': branch, branch: {'endpoint': 'https://q.example.com'}, **stored})
            assert view.endpoint == 'https://q.example.com' and CREDENTIAL_KEY not in view

    def test_the_connection_name_at_the_root_is_no_setting_and_the_view_never_serves_it(self):
        # A node that takes a connection names it at its config's root; the server reads it, the node never does
        try:
            view = resolveConfig(QDRANT, {'score': 0.25, 'connection': 'Sales DB'})
        except ConfigError as refused:
            view = refused
        assert isinstance(view, ConfigView), f'the connection name is refused: {view}'
        assert 'connection' not in view and view.score == 0.25
        with pytest.raises(ConfigError, match='unknown config key "cloud.connection"'):
            resolveConfig(QDRANT, {'mode': 'cloud', 'cloud': {'connection': 'Sales DB'}})

    @pytest.mark.parametrize(
        'declared',
        [
            {'name': 'connection', 'path': 'connection', 'type': 'string'},
            {'name': 'connection', 'properties': [{'name': 'host', 'path': 'connection.host', 'type': 'string'}]},
            {
                'name': 'auth',
                'path': 'auth',
                'type': 'string',
                'default': 'none',
                'enum': {
                    'none': {'properties': []},
                    'connection': {'properties': [{'name': 'tenant', 'path': 'connection.tenant', 'type': 'string'}]},
                },
            },
        ],
        ids=['a root setting', 'a root group', 'a root branch with properties'],
    )
    def test_a_services_json_declaring_the_connection_key_at_the_root_is_refused(self, declared):
        # The connection's name lives under that root key, so a setting there would read it; refused at load
        schema = copy.deepcopy(QDRANT)
        schema['properties'].append(declared)
        for stored in ({}, {'score': 0.25}):
            try:
                resolveConfig(schema, stored)
                refused = None
            except ConfigError as error:
                refused = str(error)
            assert refused is not None and re.search(r'Qdrant declares "connection" at the root', refused), refused

    def test_a_root_choice_named_connection_with_no_properties_stores_nothing_and_loads(self):
        # An auth mode whose choice is "connection" (the node then names one) keeps no block under that key
        schema = copy.deepcopy(QDRANT)
        schema['properties'].append(
            {
                'name': 'login',
                'path': 'login',
                'type': 'string',
                'default': 'none',
                'enum': {'none': {'properties': []}, 'connection': {'title': 'A saved connection'}},
            }
        )
        view = resolveConfig(schema, {'login': 'connection', 'connection': 'Sales DB'})
        assert view.login == 'connection' and 'connection' not in view

    def test_the_credential_name_below_the_root_is_the_nodes_own(self):
        schema = copy.deepcopy(QDRANT)
        schema['properties'].append(
            {
                'name': 'auth',
                'properties': [{'name': CREDENTIAL_KEY, 'path': f'auth.{CREDENTIAL_KEY}', 'type': 'string'}],
            }
        )
        view = resolveConfig(schema, {'auth': {CREDENTIAL_KEY: 'mine'}})
        assert view[CREDENTIAL_KEY] == 'mine'


class TestSelectors:
    """Branch selection, hoisting and nesting."""

    def test_default_branch_selected(self):
        view = resolveConfig(GOOGLE_WORKSPACE, {'service': {'adminEmail': 'a@b.c'}})
        assert set(view) == {'type', 'authType', 'access', 'customerId', 'adminEmail', 'serviceKey'}

    def test_selector_switch_flattens_to_the_other_branch(self):
        view = resolveConfig(GOOGLE_WORKSPACE, {'authType': 'user', 'user': {'userAuth': 'grant-1'}})
        assert view.userAuth == 'grant-1'
        assert 'customerId' not in view
        with pytest.raises(AttributeError):
            view.customerId

    def test_hoisted_leaf_shared_across_branches(self):
        service = resolveConfig(GOOGLE_WORKSPACE, {'access': 'readwrite', 'service': {'adminEmail': 'a@b.c'}})
        user = resolveConfig(GOOGLE_WORKSPACE, {'access': 'readwrite', 'authType': 'user'})
        assert service.access == 'readwrite'
        assert user.access == 'readwrite'
        assert service.path_of('access') == 'access'

    def test_branch_specific_leaf_not_shared(self):
        cloud = resolveConfig(QDRANT, {'cloud': {'host': 'https://x', 'apikey': {'key': 'abcd'}}})
        local = resolveConfig(QDRANT, {'mode': 'local'})
        assert cloud.host == 'https://x'
        assert cloud.path_of('host') == 'cloud.host'
        assert local.host == 'localhost'
        assert local.path_of('host') == 'local.host'
        assert 'port' in local and 'port' not in cloud

    def test_nested_selector(self):
        default = resolveConfig(QDRANT, {'cloud': {'apikey': {'key': 'abcd'}}})
        assert default.auth == 'apikey'
        assert default.key == 'abcd'
        assert 'token' not in default

        switched = resolveConfig(QDRANT, {'cloud': {'auth': 'token', 'token': {'token': 't'}}})
        assert switched.token == 't'
        assert 'key' not in switched

    def test_nested_selector_unreachable_when_outer_branch_not_selected(self):
        local = resolveConfig(QDRANT, {'mode': 'local'})
        assert 'auth' not in local

    def test_stale_selector_value_is_an_error(self):
        with pytest.raises(ConfigError, match='"authType" is set to a value that is not one of its options') as refused:
            resolveConfig(GOOGLE_WORKSPACE, {'authType': 'ldap'})
        # The options are named, never the value the config holds
        assert 'ldap' not in str(refused.value)

    def test_params_descriptors_returned(self):
        view = resolveConfig(DEPTH_ESTIMATE, {})
        assert view.params == DEPTH_ESTIMATE['params']
        assert view.param_keys == frozenset({'maxEdge'})


# ==== Hard errors ============================================================


class TestEngineWrittenType:
    """An older engine wrote "type" onto every component: null or the provider is skipped where no setting declares it."""

    def test_null_and_the_components_own_provider_are_ignored_on_a_node_that_declares_none(self):
        for stored in ({'type': None}, {'type': 'rocketride.tool_redis'}):
            before = copy.deepcopy(stored)
            view = resolveConfig(EXCLUSIVE, stored, provider='rocketride.tool_redis')
            assert view.timeout == 3.0
            assert stored == before

    def test_the_provider_comes_from_the_node_when_none_is_passed(self):
        node = NodeInfo(
            id='r_1', name='r_1', provider='rocketride.tool_redis', physicalType='python', capabilities=0, controlId=''
        )
        assert resolveConfig(EXCLUSIVE, {'type': 'rocketride.tool_redis'}, node=node).timeout == 3.0

    def test_any_other_value_is_refused_as_an_unknown_key(self):
        for value in ('webhook', '', 0, {'x': 1}):
            with pytest.raises(ConfigError, match='unknown config key "type"'):
                resolveConfig(EXCLUSIVE, {'type': value}, provider='rocketride.tool_redis')

    def test_with_no_provider_known_only_null_is_ignored(self):
        assert resolveConfig(EXCLUSIVE, {'type': None}).timeout == 3.0
        with pytest.raises(ConfigError, match='unknown config key "type"'):
            resolveConfig(EXCLUSIVE, {'type': 'rocketride.tool_redis'})

    def test_a_node_that_declares_type_reads_its_own_setting(self):
        declared = {
            'properties': [
                {'name': 'type', 'path': 'type', 'type': 'string', 'default': 'auto', 'enum': ['auto', 'keyword']}
            ]
        }
        assert resolveConfig(declared, {'type': 'keyword'}, provider='rocketride.search_exa').type == 'keyword'
        # Its own field wins: the provider's name is no value of it
        with pytest.raises(ConfigError, match='"type" must be one of'):
            resolveConfig(declared, {'type': 'rocketride.search_exa'}, provider='rocketride.search_exa')
        # A constant declared "type" (a source's) takes any stored value as it always did
        assert (
            resolveConfig(DEPTH_ESTIMATE, {'type': 'depth_estimate'}, provider='rocketride.depth_estimate').type
            == 'depth_estimate'
        )


class TestHardErrors:
    """Unknown keys, unreachable-branch keys and out-of-range values are hard errors naming the key."""

    def test_unknown_key(self):
        with pytest.raises(ConfigError, match='unknown config key "mdoel"'):
            resolveConfig(DEPTH_ESTIMATE, {'mdoel': 'x'})

    def test_unknown_nested_key(self):
        with pytest.raises(ConfigError, match='unknown config key "tuning.thread"'):
            resolveConfig(DEPTH_ESTIMATE, {'tuning': {'thread': 3}})

    def test_old_profile_shape_is_unknown(self):
        with pytest.raises(ConfigError, match='unknown config key "profile"'):
            resolveConfig(DEPTH_ESTIMATE, {'profile': 'default', 'default': {'model': 'm'}})

    def test_unreachable_branch_key_is_tolerated(self):
        stored = {'service': {'adminEmail': 'a@b.c'}, 'user': {'userAuth': 'g'}}
        before = copy.deepcopy(stored)
        view = resolveConfig(GOOGLE_WORKSPACE, stored)
        assert 'userAuth' not in view
        assert stored == before
        switched = resolveConfig(GOOGLE_WORKSPACE, {**stored, 'authType': 'user'})
        assert switched.userAuth == 'g'
        assert 'adminEmail' not in switched

    def test_unreachable_nested_branch_key_is_tolerated(self):
        stored = {'cloud': {'apikey': {'key': 'abcd'}, 'token': {'token': 't'}}}
        view = resolveConfig(QDRANT, stored)
        assert view.key == 'abcd'
        assert 'token' not in view
        assert resolveConfig(QDRANT, {'cloud': {**stored['cloud'], 'auth': 'token'}}).token == 't'

    def test_unreachable_branch_value_is_not_validated(self):
        view = resolveConfig(QDRANT, {'mode': 'local', 'cloud': {'apikey': {'key': 'x'}}})
        assert view.host == 'localhost'
        assert 'key' not in view

    def test_out_of_range(self):
        # The bound is named, never the rejected value (a numeric secret in the wrong field must not print)
        with pytest.raises(ConfigError, match='"maxEdge" must be <= 4096') as raised:
            resolveConfig(DEPTH_ESTIMATE, {'maxEdge': 9000})
        assert '9000' not in str(raised.value)
        with pytest.raises(ConfigError, match='"score" must be >= 0') as raised:
            resolveConfig(QDRANT, {'score': -0.1})
        assert '-0.1' not in str(raised.value)

    def test_an_exclusive_bound_is_enforced(self):
        """A value ON an exclusive bound is refused; one just inside it resolves.

        That is the case an inclusive bound accepts and an exclusive one must not, so a fix that
        merely re-read `minimum` would pass every other case here.
        """
        # The bound is named, never the rejected value
        with pytest.raises(ConfigError, match='"timeout" must be > 0') as raised:
            resolveConfig(EXCLUSIVE, {'timeout': 0})
        assert '0.0' not in str(raised.value)
        with pytest.raises(ConfigError, match='"tries" must be > 0'):
            resolveConfig(EXCLUSIVE, {'tries': 0})
        with pytest.raises(ConfigError, match='"ratio" must be < 1'):
            resolveConfig(EXCLUSIVE, {'ratio': 1})

        # Just inside each bound still resolves, or "refuses 0" would be indistinguishable from
        # a validator that refuses every number
        view = resolveConfig(EXCLUSIVE, {'timeout': 0.001, 'ratio': 0.999, 'tries': 1})
        assert view.timeout == 0.001
        assert view.ratio == 0.999
        assert view.tries == 1

    def test_a_number_that_is_not_finite_is_refused_before_any_bound(self):
        """A number that is not finite is refused before any bound is asked.

        Every comparison with NaN is False, so it would otherwise satisfy all of them at once.
        """
        for bad in (float('nan'), float('inf'), float('-inf')):
            with pytest.raises(ConfigError, match='"timeout" must be a finite number'):
                resolveConfig(EXCLUSIVE, {'timeout': bad})

        # The control: an ordinary float in range is untouched by the new check
        assert resolveConfig(EXCLUSIVE, {'timeout': 1.5}).timeout == 1.5

    def test_a_bool_is_refused_as_a_type_and_never_reaches_a_bound(self):
        """``isinstance(True, int)`` is True in Python, so a bool could have satisfied a bound.

        It cannot: the type check excludes bool for both numeric kinds and the value returns on a
        type mismatch, so ``True`` is reported as the wrong type rather than compared with 0.
        """
        with pytest.raises(ConfigError, match='"timeout" expects number, got bool'):
            resolveConfig(EXCLUSIVE, {'timeout': True})
        with pytest.raises(ConfigError, match='"tries" expects integer, got bool'):
            resolveConfig(EXCLUSIVE, {'tries': True})

    def test_type_mismatch(self):
        with pytest.raises(ConfigError, match='"maxEdge" expects integer, got str'):
            resolveConfig(DEPTH_ESTIMATE, {'maxEdge': '640'})
        with pytest.raises(ConfigError, match='"tuning.tags" expects array'):
            resolveConfig(DEPTH_ESTIMATE, {'tuning': {'tags': 'a,b'}})

    def test_enum_violation(self):
        with pytest.raises(ConfigError, match='"access" must be one of'):
            resolveConfig(GOOGLE_WORKSPACE, {'access': 'admin', 'service': {'adminEmail': 'a@b.c'}})

    def test_required(self):
        with pytest.raises(ConfigError, match='"service.adminEmail" is required'):
            resolveConfig(GOOGLE_WORKSPACE, {})

    @pytest.mark.parametrize('blank', ['   ', '\t', '\r\n', ' \t \n '], ids=['spaces', 'tab', 'crlf', 'mixed'])
    def test_a_required_string_of_only_whitespace_is_missing(self, blank):
        """Text with nothing but whitespace in it is no value: a required leaf holding it is missing."""
        with pytest.raises(ConfigError, match='"service.adminEmail" is required'):
            resolveConfig(GOOGLE_WORKSPACE, {'service': {'adminEmail': blank}})

    def test_a_required_strings_surrounding_whitespace_is_kept_as_written(self):
        """Only a blank value is missing; a value with text in it resolves unchanged, its spaces included."""
        assert resolveConfig(GOOGLE_WORKSPACE, {'service': {'adminEmail': ' a@b.c '}}).adminEmail == ' a@b.c '

    def test_an_optional_string_of_only_whitespace_resolves_as_written(self):
        """A leaf that is not required may hold whitespace: the rule is about missing values only."""
        view = resolveConfig(GOOGLE_WORKSPACE, {'service': {'adminEmail': 'a@b.c', 'customerId': '   '}})
        assert view.customerId == '   '

    def test_a_required_item_field_of_only_whitespace_is_missing(self):
        """The rule holds inside an array item, which a call's parameters set as well as a saved config."""
        view = resolveConfig(DETECTOR, {'iqr': {'quantiles': 4}})
        with pytest.raises(ConfigError, match=r'"rules\[0\].field" is required'):
            view.overlay({'rules': [{'field': '  ', 'limit': 1}]})

    def test_min_length(self):
        with pytest.raises(ConfigError, match='"cloud.apikey.key" must be at least 4 characters'):
            resolveConfig(QDRANT, {'cloud': {'apikey': {'key': 'ab'}}})

    def test_all_problems_reported_together(self):
        with pytest.raises(ConfigError) as info:
            resolveConfig(DEPTH_ESTIMATE, {'maxEdge': 1, 'bogus': True})
        assert '"maxEdge" must be >= 64' in str(info.value)
        assert 'unknown config key "bogus"' in str(info.value)

    def test_an_empty_block_for_a_branch_with_only_hoisted_leaves_is_allowed(self):
        # Every leaf of both branches is hoisted to the selector's level, so no
        # path lies under the branch; a stored empty block for it is still a
        # declared block, not an unknown key
        from tests.rocketlib.schemas import _leaf

        schema = {
            'properties': [
                {
                    'name': 'mode',
                    'path': 'mode',
                    'type': 'string',
                    'default': 'a',
                    'enum': {
                        'a': {'properties': [_leaf('shared', 'shared', type='string', default='x')]},
                        'b.1': {'properties': [_leaf('shared', 'shared', type='string', default='x')]},
                    },
                },
                _leaf('shared', 'shared', type='string', default='x'),
            ],
            'params': [],
            'capabilities': 0,
        }
        assert resolveConfig(schema, {'mode': 'a', 'a': {}, 'b.1': {}}).shared == 'x'
        assert resolveConfig(schema, {'mode': 'b.1', 'b.1': {}}).mode == 'b.1'

    def test_a_flat_dotted_group_key_is_refused(self):
        # "cloud.apikey" written as one key with the leaf beneath it: a reader
        # addressed by path descends object by object and never reaches the
        # value, so the shape is refused rather than read as missing
        with pytest.raises(ConfigError, match='"cloud.apikey" must be written nested'):
            resolveConfig(QDRANT, {'mode': 'cloud', 'cloud.apikey': {'key': 'abcd'}})
        with pytest.raises(ConfigError, match='"cloud.apikey.key" must be written nested'):
            resolveConfig(QDRANT, {'mode': 'cloud', 'cloud': {'apikey.key': 'abcd'}})
        assert resolveConfig(QDRANT, {'mode': 'cloud', 'cloud': {'apikey': {'key': 'abcd'}}}).key == 'abcd'

    def test_a_branch_with_a_dotted_name_split_into_nesting_is_refused(self):
        # A branch named "gpt-5.2" is ONE key of the stored tree, as the node form writes it. Split at its dot
        # ("gpt-5" > "2") the tree is an unknown key, never read as the branch's settings
        from tests.rocketlib.schemas import _leaf

        schema = {
            'properties': [
                {
                    'name': 'model',
                    'path': 'model',
                    'type': 'string',
                    'default': 'gpt-5.2',
                    'enum': {'gpt-5.2': {'properties': [_leaf('tokens', 'gpt-5.2.tokens', type='integer', default=1)]}},
                },
            ],
            'params': [],
            'capabilities': 0,
        }
        assert resolveConfig(schema, {'model': 'gpt-5.2', 'gpt-5.2': {'tokens': 3}}).tokens == 3
        with pytest.raises(ConfigError, match='unknown config key "gpt-5"'):
            resolveConfig(schema, {'model': 'gpt-5.2', 'gpt-5': {'2': {'tokens': 3}}})

    def test_a_split_name_whose_head_is_another_declared_branch_is_refused(self):
        # Both "gpt-5" and "gpt-5.2" are branches: "gpt-5" > "2" walks into the real "gpt-5" block, whose level
        # holds no key "2", even though the dot-joined path spells the branch "gpt-5.2"
        from tests.rocketlib.schemas import _leaf

        schema = {
            'properties': [
                {
                    'name': 'model',
                    'path': 'model',
                    'type': 'string',
                    'default': 'gpt-5.2',
                    'enum': {
                        'gpt-5': {'properties': [_leaf('tokens', 'gpt-5.tokens', type='integer', default=1)]},
                        'gpt-5.2': {'properties': [_leaf('tokens', 'gpt-5.2.tokens', type='integer', default=1)]},
                    },
                },
            ],
            'params': [],
            'capabilities': 0,
        }
        assert resolveConfig(schema, {'model': 'gpt-5.2', 'gpt-5.2': {'tokens': 3}}).tokens == 3
        assert resolveConfig(schema, {'model': 'gpt-5', 'gpt-5': {'tokens': 4}}).tokens == 4
        with pytest.raises(ConfigError, match='unknown config key "gpt-5.2"'):
            resolveConfig(schema, {'model': 'gpt-5.2', 'gpt-5': {'2': {'tokens': 3}}})

    def test_array_items_validated(self):
        with pytest.raises(ConfigError, match=r'"tuning.tags\[1\]" expects string'):
            resolveConfig(DEPTH_ESTIMATE, {'tuning': {'tags': ['ok', 2]}})

    def test_array_of_scalars_resolves_as_the_list(self):
        # A stored array is a LEAF value, not a nested level: it is kept whole,
        # its elements are checked against the item descriptor, and the default
        # applies when nothing is stored
        view = resolveConfig(DEPTH_ESTIMATE, {'tuning': {'tags': ['fast', 'gpu']}})
        assert view.tags == ['fast', 'gpu']
        assert view['tags'] == ['fast', 'gpu']
        assert resolveConfig(DEPTH_ESTIMATE, {}).tags == []
        assert resolveConfig(DEPTH_ESTIMATE, {'tuning': {'tags': []}}).tags == []


# ==== ConfigView =============================================================


class TestConfigView:
    """Schema-only, read-only, attribute and item access, param awareness."""

    @pytest.fixture
    def view(self) -> ConfigView:
        return resolveConfig(DEPTH_ESTIMATE, {'model': 'tiny'})

    def test_attribute_and_item_access(self, view):
        assert view.model == 'tiny'
        assert view['model'] == 'tiny'
        assert view.get('revision') == 'main'

    def test_typo_is_attribute_error(self, view):
        with pytest.raises(AttributeError, match='"mdoel" is not a config key'):
            view.mdoel
        with pytest.raises(KeyError):
            view['mdoel']

    def test_read_only(self, view):
        with pytest.raises(TypeError):
            view.model = 'x'
        with pytest.raises(TypeError):
            view['model'] = 'x'
        with pytest.raises(TypeError):
            del view.model

    def test_knows_param_keys(self, view):
        assert view.param_keys == frozenset({'maxEdge'})
        assert view.capabilities == CAP_GPU
        # Nothing in a config is filled from an environment, so the view tracks no env-valued keys
        assert not hasattr(view, 'env_keys')

    def test_restricted_refuses_param_always(self, view):
        restricted = view.restricted(refuse_params=True)
        with pytest.raises(ConfigError, match='"maxEdge" is a parameter; read it from self.settings in IInstance'):
            restricted.maxEdge
        with pytest.raises(ConfigError):
            restricted['maxEdge']
        assert restricted.apikey == 'sk-depth-default'
        assert restricted.restricted(refuse_params=False).maxEdge == 640

    def test_a_placeholder_value_is_validated_as_written(self):
        # A ${...} value has no exemption: in an integer field it is a string, refused like any other
        with pytest.raises(ConfigError, match='"maxEdge" expects integer, got str'):
            resolveConfig(DEPTH_ESTIMATE, {'maxEdge': '${ROCKETRIDE_EDGE}'})

    def test_overlay_params_by_path_or_name(self, view):
        assert view.overlay({'maxEdge': 1024}).maxEdge == 1024
        assert view.overlay({view.path_of('maxEdge'): 256}).maxEdge == 256
        assert view.maxEdge == 640

    def test_overlay_refuses_non_param(self, view):
        with pytest.raises(ConfigError, match='"model" is not a parameter'):
            view.overlay({'model': 'other'})
        with pytest.raises(ConfigError, match='"nope" is not a config key'):
            view.overlay({'nope': 1})

    def test_overlay_validates(self, view):
        with pytest.raises(ConfigError, match='"maxEdge" must be <= 4096'):
            view.overlay({'maxEdge': 9000})

    def test_group_leaves_flatten(self, view):
        assert view.threads == 2
        assert view.path_of('threads') == 'tuning.threads'
        assert resolveConfig(DEPTH_ESTIMATE, {'tuning': {'threads': 8}}).threads == 8

    def test_short_name_collision_is_an_error(self):
        schema = copy.deepcopy(DEPTH_ESTIMATE)
        schema['properties'].append({'name': 'threads', 'path': 'threads', 'type': 'integer', 'default': 1})
        with pytest.raises(ConfigError, match='both resolve to "threads"'):
            resolveConfig(schema, {})

    def test_param_keys_come_from_the_descriptors(self):
        # The engine strips "param" from the resolved leaf; the descriptors are
        # the record, so a leaf with no flag is a parameter when one names it
        leaf = next(p for p in DEPTH_ESTIMATE['properties'] if p.get('name') == 'maxEdge')
        assert 'param' not in leaf
        assert resolveConfig(DEPTH_ESTIMATE, {}).param_keys == frozenset({'maxEdge'})
        assert resolveConfig({**DEPTH_ESTIMATE, 'params': []}, {}).param_keys == frozenset()


# ==== Selector, branch and array parameters (plan 5.1) ======================


class TestSelectorParams:
    """A call's selector values apply first and re-resolve; leaves must be reachable; arrays check their items."""

    STORED = {'iqr': {'quantiles': 4}}

    @pytest.fixture
    def view(self) -> ConfigView:
        return resolveConfig(DETECTOR, self.STORED).restricted(refuse_params=True)

    def test_every_branch_leaf_is_known_as_a_param(self, view):
        assert view.param_keys == frozenset(
            {'method', 'criticalThreshold', 'sensitivity', 'windowSize', 'frames', 'rules'}
        )
        assert {'iqr.sensitivity', 'z_score.sensitivity', 'method'} <= view.param_paths
        assert 'iqr.quantiles' not in view.param_paths

    def test_a_leaf_of_the_selected_branch_overlays_flat(self, view):
        settings = view.overlay({'z_score.sensitivity': 3.5, 'criticalThreshold': 4.0})
        assert (settings.sensitivity, settings.criticalThreshold, settings.method) == (3.5, 4.0, 'z_score')
        # The short key of the selected branch names the same leaf
        assert view.overlay({'sensitivity': 2.5}).path_of('sensitivity') == 'z_score.sensitivity'

    def test_a_selector_param_reresolves_to_the_calls_branch(self, view):
        settings = view.overlay({'method': 'iqr'})
        assert settings.method == 'iqr'
        assert settings.sensitivity == 1.5
        assert settings.path_of('sensitivity') == 'iqr.sensitivity'
        assert settings.quantiles == 4
        assert 'windowSize' not in settings
        # The control's own view is untouched, and settings never refuse
        assert view.to_dict()['method'] == 'z_score'
        assert settings.method == 'iqr'

    def test_selector_first_then_the_branch_leaf(self, view):
        settings = view.overlay({'iqr.sensitivity': 0.5, 'method': 'iqr'})
        assert (settings.method, settings.sensitivity) == ('iqr', 0.5)

    def test_a_leaf_the_calls_branch_set_does_not_reach_is_refused(self, view):
        with pytest.raises(ConfigError) as info:
            view.overlay({'iqr.sensitivity': 0.5})
        assert info.value.problems == {'iqr.sensitivity': 'is under a branch this call does not select'}
        with pytest.raises(ConfigError, match='"z_score.windowSize" is under a branch this call does not select'):
            view.overlay({'method': 'iqr', 'z_score.windowSize': 50})

    def test_a_branch_that_does_not_resolve_is_refused_naming_the_selector(self):
        # Nothing stored for the iqr branch's required (non-param) leaf
        bare = resolveConfig(DETECTOR, {})
        with pytest.raises(ConfigError) as info:
            bare.overlay({'method': 'iqr'})
        assert list(info.value.problems) == ['method']
        assert '"iqr.quantiles" is required' in info.value.problems['method']

    def test_a_stale_selector_value_is_refused(self, view):
        with pytest.raises(ConfigError, match='"method" must be one of'):
            view.overlay({'method': 'mad'})

    def test_a_selector_param_reresolves_with_the_root_type_the_engine_wrote(self):
        # THE SERVER'S OWN SHAPE: it resolves a component's config with the
        # provider and NO node (ai.common.node_config), and the view keeps the
        # stored tree as the caller wrote it - the engine-written root "type"
        # included. A call that moves a selector re-resolves that tree, so the
        # echo this resolve skipped has to be skipped again; the provider is
        # what decides that, and a re-resolve without it refused the parameter
        # as an unknown config key on a node whose own resolution takes the
        # same config and the same value
        # DETECTOR itself DECLARES a root "type" (a constant), and a declared
        # name is read as the node's own setting and never as the engine's
        # echo - so the schema here is DETECTOR without that leaf, which is
        # the shape every node that meets the echo has
        echoed = copy.deepcopy(DETECTOR)
        echoed['properties'] = [prop for prop in echoed['properties'] if prop.get('name') != 'type']

        stored = {**self.STORED, 'type': 'anomaly_detect'}
        view = resolveConfig(echoed, stored, provider='anomaly_detect').restricted(refuse_params=True)
        settings = view.overlay({'method': 'iqr'})
        assert (settings.method, settings.quantiles) == ('iqr', 4)

        # The same through a node's own record, which carries the provider
        # itself: this path always worked, and is here so a regression in
        # either one cannot hide behind the other
        node = NodeInfo(
            id='d_1', name='d_1', provider='anomaly_detect', physicalType='python', capabilities=0, controlId=''
        )
        by_node = resolveConfig(echoed, stored, node=node).restricted(refuse_params=True)
        assert by_node.overlay({'method': 'iqr'}).method == 'iqr'

        # AND THE ECHO IS STILL THE ONLY THING SKIPPED: a root "type" that is
        # not the provider is an unknown key on the way back as it is on the
        # way in, so this is not a hole the fix opened
        other = resolveConfig(echoed, {**self.STORED, 'type': None}, provider='anomaly_detect')
        assert other.overlay({'method': 'iqr'}).method == 'iqr'
        with pytest.raises(ConfigError, match='unknown config key "type"'):
            resolveConfig(echoed, {**self.STORED, 'type': 'another_node'}, provider='anomaly_detect')

    def test_every_problem_is_named(self, view):
        with pytest.raises(ConfigError) as info:
            view.overlay({'metric': 'x', 'nope': 1, 'criticalThreshold': 99})
        assert set(info.value.problems) == {'metric', 'nope', 'criticalThreshold'}
        assert info.value.problems['metric'] == 'is not a parameter of this node'
        assert info.value.problems['nope'] == 'is not a config key of this node'
        assert 'must be <= 20.0' in info.value.problems['criticalThreshold']

    def test_reresolution_is_cached_per_selector_values(self, view, monkeypatch):
        import rocketlib.config as config_module

        calls = []
        index_calls = []
        resolve = config_module.resolveConfig
        index_fn = config_module._index_schema

        def counting(*args, **kwargs):
            calls.append(1)
            return resolve(*args, **kwargs)

        def counting_index(*args, **kwargs):
            index_calls.append(1)
            return index_fn(*args, **kwargs)

        monkeypatch.setattr(config_module, 'resolveConfig', counting)
        monkeypatch.setattr(config_module, '_index_schema', counting_index)

        first = view.overlay({'method': 'iqr'})
        again = view.overlay({'method': 'iqr'})
        other = view.overlay({'method': 'iqr', 'iqr.sensitivity': 0.7})
        another = view.overlay({'method': 'iqr', 'iqr.sensitivity': 0.9, 'criticalThreshold': 6.0})
        assert first.to_dict() == again.to_dict()
        assert other.sensitivity == 0.7
        assert (another.sensitivity, another.criticalThreshold) == (0.9, 6.0)
        assert len(calls) == 1, 'varying non-selector params must reuse the selector branch cache'
        assert len(index_calls) == 0, 're-resolution must reuse the cached schema index'

        # Switching to a different selector value triggers a second resolution (still reusing the index)
        switched = view.overlay({'method': 'z_score', 'criticalThreshold': 4.5})
        assert (switched.method, switched.criticalThreshold) == ('z_score', 4.5)
        assert len(calls) == 2
        assert len(index_calls) == 0

        # A plain overlay (no selector among the params) never re-resolves
        view.overlay({'criticalThreshold': 5.0})
        assert len(calls) == 2

    def test_reresolution_handles_required_param_leaf_supplied_with_selector(self, monkeypatch):
        """A branch with a required param leaf (no stored/default value) resolves when supplied per-call and caches."""
        import rocketlib.config as config_module

        schema = copy.deepcopy(DETECTOR)
        schema['params'] = list(schema['params']) + [{'field': 'iqr.quantiles', 'type': 'integer'}]
        bare = resolveConfig(schema, {})

        # Omitting the required leaf still fails naming the selector
        with pytest.raises(ConfigError) as info:
            bare.overlay({'method': 'iqr'})
        assert list(info.value.problems) == ['method']

        calls = []
        resolve = config_module.resolveConfig
        monkeypatch.setattr(config_module, 'resolveConfig', lambda *a, **kw: (calls.append(1), resolve(*a, **kw))[1])

        s1 = bare.overlay({'method': 'iqr', 'iqr.quantiles': 4})
        s2 = bare.overlay({'method': 'iqr', 'iqr.quantiles': 8})
        assert s1.quantiles == 4
        assert s2.quantiles == 8
        # Second call with a different value for the same required param key hits the fallback cache
        assert len(calls) == 2  # 1 failed selector-only attempt + 1 succeeded fallback on s1; 0 on s2

    def test_scalar_array_items_are_validated(self, view):
        assert view.overlay({'frames': [1, 456, 712]}).frames == [1, 456, 712]
        with pytest.raises(ConfigError, match=r'"frames\[1\]" must be >= 0'):
            view.overlay({'frames': [1, -2]})
        with pytest.raises(ConfigError, match=r'"frames\[0\]" expects integer'):
            view.overlay({'frames': ['1']})

    def test_object_array_items_are_validated(self, view):
        rows = [{'field': 'cpu', 'limit': 90}, {'field': 'mem'}]
        assert view.overlay({'rules': rows}).rules == rows
        with pytest.raises(ConfigError, match=r'"rules\[0\]" has no field "bogus"'):
            view.overlay({'rules': [{'field': 'cpu', 'bogus': 1}]})
        with pytest.raises(ConfigError, match=r'"rules\[0\].field" is required'):
            view.overlay({'rules': [{'limit': 1}]})
        with pytest.raises(ConfigError, match=r'"rules\[0\].limit" must be <= 100'):
            view.overlay({'rules': [{'field': 'cpu', 'limit': 101}]})
        with pytest.raises(ConfigError, match=r'"rules\[0\]" expects object'):
            view.overlay({'rules': ['cpu']})

    @staticmethod
    def _with_nested_items() -> ConfigView:
        """DETECTOR plus an array of arrays and an object item holding a group."""
        schema = copy.deepcopy(DETECTOR)
        cell = {'name': 'cell', 'path': 'grid[].row[].cell', 'type': 'integer', 'minimum': 0}
        schema['properties'].append(
            {
                'name': 'grid',
                'path': 'grid',
                'type': 'array',
                'default': [],
                'item': {'name': 'row', 'path': 'grid[].row', 'type': 'array', 'item': cell},
            }
        )
        rules = next(prop for prop in schema['properties'] if prop.get('name') == 'rules')
        rules['item']['properties'].append(
            {
                'name': 'limits',
                'properties': [
                    {'name': 'max', 'path': 'rules[].rule.limits.max', 'type': 'integer', 'minimum': 0},
                ],
            }
        )
        # A selector directly on the item, and one inside a group: each
        # branch's block sits beside its selector
        bounded = {'name': 'max', 'path': 'rules[].rule.window.bounded.max', 'type': 'integer', 'minimum': 0}
        host = {'name': 'name', 'path': 'rules[].rule.host.name', 'type': 'string', 'required': True}
        rules['item']['properties'] += [
            {
                'name': 'scope',
                'path': 'rules[].rule.scope',
                'type': 'string',
                'default': 'all',
                'enum': {'all': {'properties': []}, 'host': {'properties': [host]}},
            },
            {
                'name': 'window',
                'properties': [
                    {
                        'name': 'mode',
                        'path': 'rules[].rule.window.mode',
                        'type': 'string',
                        'enum': {'open': {'properties': []}, 'bounded': {'properties': [bounded]}},
                    }
                ],
            },
        ]
        schema['params'].append({'field': 'grid', 'type': 'array', 'default': [], 'tool': True})
        return resolveConfig(schema, {})

    def test_nested_array_items_are_validated(self):
        view = self._with_nested_items()
        assert view.overlay({'grid': [[1, 2]]}).grid == [[1, 2]]
        with pytest.raises(ConfigError, match=r'"grid\[0\]" expects array'):
            view.overlay({'grid': ['bad']})
        with pytest.raises(ConfigError, match=r'"grid\[0\]\[0\]" expects integer'):
            view.overlay({'grid': [['bad']]})
        with pytest.raises(ConfigError, match=r'"grid\[0\]\[1\]" must be >= 0'):
            view.overlay({'grid': [[1, -1]]})

    def test_grouped_fields_inside_object_items_are_validated(self):
        view = self._with_nested_items()
        rows = [{'field': 'cpu', 'limits': {'max': 3}}, {'field': 'mem'}]
        assert view.overlay({'rules': rows}).rules == rows
        with pytest.raises(ConfigError, match=r'"rules\[0\].limits" expects object'):
            view.overlay({'rules': [{'field': 'cpu', 'limits': 3}]})
        with pytest.raises(ConfigError, match=r'"rules\[0\].limits.max" must be >= 0'):
            view.overlay({'rules': [{'field': 'cpu', 'limits': {'max': -1}}]})
        with pytest.raises(ConfigError, match=r'"rules\[0\].limits" has no field "min"'):
            view.overlay({'rules': [{'field': 'cpu', 'limits': {'min': 1}}]})

    def test_selector_branch_blocks_inside_object_items_are_validated(self):
        view = self._with_nested_items()
        rows = [
            {'field': 'cpu', 'window': {'mode': 'bounded', 'bounded': {'max': 3}}},
            {'field': 'mem', 'window': {'mode': 'open'}},
            {'field': 'io', 'scope': 'host', 'host': {'name': 'web-1'}},
        ]
        assert view.overlay({'rules': rows}).rules == rows
        refused = {
            r'"rules\[0\].window.bounded" is the block of a branch "mode" does not select': {
                'field': 'cpu',
                'window': {'mode': 'open', 'bounded': {'max': 3}},
            },
            r'"rules\[0\].window.bounded.max" must be >= 0': {
                'field': 'cpu',
                'window': {'mode': 'bounded', 'bounded': {'max': -1}},
            },
            r'"rules\[0\].window.bounded" has no field "min"': {
                'field': 'cpu',
                'window': {'mode': 'bounded', 'bounded': {'min': 1}},
            },
            r'"rules\[0\].host.name" is required': {'field': 'cpu', 'scope': 'host', 'host': {}},
            r'"rules\[0\].host" is the block of a branch "scope" does not select': {
                'field': 'cpu',
                'host': {'name': 'web-1'},
            },
        }
        for message, row in refused.items():
            with pytest.raises(ConfigError, match=message):
                view.overlay({'rules': [row]})
        # A null in the place of a branch the row does not select counts as no block: the row is left as it is
        unset = [{'field': 'cpu', 'window': {'mode': 'open', 'bounded': None}}, {'field': 'io', 'host': None}]
        assert view.overlay({'rules': unset}).rules == unset

    def test_leaf_path_resolves_any_branch(self, view):
        assert view.leaf_path('iqr.sensitivity') == 'iqr.sensitivity'
        assert view.leaf_path('windowSize') == 'z_score.windowSize'
        assert view.leaf_path('quantiles') == 'iqr.quantiles'
        assert view.leaf_path('nope') is None


class TestNodeGroup:
    """``config.node``: the reserved identity record on every view (plan 5.6.4)."""

    NODE = NodeInfo(
        id='depth_1',
        name='Depth',
        provider='rocketride.depth_estimate',
        physicalType='python',
        capabilities=CAP_GPU,
        controlId='control-1',
    )

    def test_record_by_attribute_item_and_in(self):
        view = resolveConfig(DEPTH_ESTIMATE, {}, node=self.NODE)
        assert view.node is self.NODE
        assert view['node'] is self.NODE
        assert 'node' in view
        assert (
            view.node.id,
            view.node.name,
            view.node.provider,
            view.node.physicalType,
            view.node.capabilities,
            view.node.controlId,
        ) == ('depth_1', 'Depth', 'rocketride.depth_estimate', 'python', CAP_GPU, 'control-1')

    def test_record_is_not_a_declared_key(self):
        view = resolveConfig(DEPTH_ESTIMATE, {}, node=self.NODE)
        assert 'node' not in list(view)
        assert 'node' not in view.to_dict()
        assert len(view) == len(view.to_dict())

    def test_record_is_read_only(self):
        view = resolveConfig(DEPTH_ESTIMATE, {}, node=self.NODE)
        with pytest.raises(AttributeError):
            view.node.id = 'other'
        with pytest.raises(TypeError):
            view.node = self.NODE

    def test_record_rides_derived_views(self):
        view = resolveConfig(DEPTH_ESTIMATE, {}, node=self.NODE)
        assert view.restricted(refuse_params=True).node is self.NODE
        assert view.overlay({'maxEdge': 1024}).node is self.NODE
        assert view.overlay(None).node is self.NODE

    def test_no_identity_is_the_empty_record(self):
        view = resolveConfig(DEPTH_ESTIMATE, {})
        assert view.node == NodeInfo(id='', name='', provider='', physicalType='', capabilities=0, controlId='')

    def test_schema_leaf_named_node_is_refused(self):
        # The one reserved name: a services.json declaring it is refused at
        # load, naming the service, whatever the stored values
        schema = copy.deepcopy(DEPTH_ESTIMATE)
        schema['properties'].append({'name': 'node', 'path': 'node', 'type': 'string', 'title': 'Node'})
        with pytest.raises(ConfigError, match=r'"node".*Depth estimate.*reserved'):
            resolveConfig(schema, {})
        with pytest.raises(ConfigError, match=r'reserved'):
            resolveConfig(schema, {'node': 'x'}, node=self.NODE)


# ==== Dotted names across the shipped nodes ==================================


def _dotted_names(indexed):
    """Every declared name holding a dot, with the level it is declared at: ``(level, name)``."""
    return sorted((level, name) for level, names in indexed.children.items() for name in names if '.' in name)


def test_every_shipped_nodes_dotted_names_refuse_the_split_form():
    """
    For every name a shipped node declares that holds a dot, the stored tree split at that dot is refused.

    The resolver and the node form store such a name as one key ("rerank-english-v3.0"); read as a path, the
    split tree ("rerank-english-v3" > "0") would spell the same dotted path and pass as that setting.
    """
    from rocketlib import IJson, getServiceDefinitions
    from rocketlib.config import _index_schema, _segments

    from ai.common.node_config import node_schema

    listed = IJson.toDict(getServiceDefinitions([], True))
    services = listed.get('services', listed)
    checked, passed_split = 0, []
    for provider in sorted(services):
        schema = node_schema(provider)
        if schema is None:
            continue
        indexed = _index_schema(schema)
        for level, name in _dotted_names(indexed):
            head, tail = name.split('.', 1)
            stored: dict = {}
            node = stored
            for segment in _segments(level, indexed) if level else []:
                node = node.setdefault(segment, {})
            node[head] = {tail: {}}
            split_path = f'{level}.{head}' if level else head
            try:
                resolveConfig(schema, stored)
            except ConfigError as error:
                # The split head, or, where the head is itself a declared name ("gpt-5"), the key inside it
                if f'unknown config key "{split_path}' in str(error):
                    checked += 1
                    continue
            passed_split.append(f'{provider}: {split_path} > {tail}')
    assert passed_split == []
    assert checked > 0


# ==== Empty text, and a null in a list =========================================


def _one(**leaf):
    """A schema of one setting, named ``name``."""
    leaf = {'name': 'name', 'path': 'name', 'type': 'string', 'title': 'Name', **leaf}
    return {'protocol': 'x://', 'title': 'X', 'properties': [leaf], 'params': [{'field': 'name', 'tool': True}]}


class TestEmptyText:
    """A text setting with a default refuses empty text its own rule refuses: the default does not stand in for it."""

    @pytest.mark.parametrize(
        'rule, problem',
        [
            ({'minLength': 1}, '"name" must be at least 1 characters'),
            ({'minLength': 1, 'maxLength': 32}, '"name" must be at least 1 characters'),
            ({'pattern': '^[a-z]+$'}, '"name" must have the form ^[a-z]+$'),
            ({'pattern': '^[a-z]+$', 'patternDescription': 'must be a word'}, '"name" must be a word'),
        ],
        ids=['minLength', 'both-lengths', 'pattern', 'pattern-in-words'],
    )
    def test_refused_where_the_rule_and_a_default_say_so(self, rule, problem):
        """R01-C02-05-b2. Before: it passed validate and publish, and every call failed in the node."""
        with pytest.raises(ConfigError) as refused:
            resolveConfig(_one(default='text', **rule), {'name': ''})
        assert problem in str(refused.value)
        # Left out, or null: the default
        assert resolveConfig(_one(default='text', **rule), {})['name'] == 'text'
        assert resolveConfig(_one(default='text', **rule), {'name': None})['name'] == 'text'

    @pytest.mark.parametrize(
        'leaf',
        [
            {'default': 'text'},
            {'default': 'text', 'minLength': 0},
            {'default': 'text', 'pattern': '^[a-z]*$'},
            {'minLength': 1},
            {'default': '', 'minLength': 3},
            {'default': None, 'pattern': '^[a-z]+$'},
            {'default': 'a', 'enum': [['a', 'A'], ['b', 'B']]},
            {'default': 'a', 'minLength': 1, 'enum': [['a', 'A'], ['b', 'B']]},
            {'default': 9200, 'type': 'integer', 'minimum': 1},
            {'default': True, 'type': 'boolean'},
            {'default': 'text', 'pattern': '^[a-z'},
        ],
        ids=lambda leaf: ' '.join(f'{k}={v}' for k, v in leaf.items()),
    )
    def test_reaches_the_node_as_written(self, leaf):
        """No rule, no default, an empty default, a choice, a number, a switch: the node reads it its own way."""
        assert resolveConfig(_one(**leaf), {'name': ''})['name'] == ''

    def test_a_required_one_keeps_its_sentence(self):
        """One problem, the one it always had."""
        with pytest.raises(ConfigError) as refused:
            resolveConfig(_one(required=True, default='text', minLength=1), {'name': ''})
        assert '"name" is required' in str(refused.value)
        assert 'characters' not in str(refused.value)

    def test_a_call_may_not_pass_one_either(self):
        """A parameter is held to the rule a saved setting is."""
        view = resolveConfig(_one(default='text', minLength=1), {}).restricted(refuse_params=True)
        with pytest.raises(ConfigError) as refused:
            view.overlay({'name': ''})
        assert refused.value.problems == {'name': '"name" must be at least 1 characters'}

    def test_one_inside_a_list_is_left_to_the_node(self):
        """Some nodes skip a half-filled row on purpose."""
        rows = {
            'name': 'rows',
            'path': 'rows',
            'type': 'array',
            'item': {
                'type': 'object',
                'properties': [{'name': 'column', 'type': 'string', 'default': 'a', 'minLength': 2}],
            },
        }
        words = {
            'name': 'words',
            'path': 'words',
            'type': 'array',
            'item': {'type': 'string', 'default': 'a', 'minLength': 1},
        }
        schema = {'protocol': 'x://', 'title': 'X', 'properties': [rows, words]}
        stored = {'rows': [{'column': ''}], 'words': ['']}
        assert resolveConfig(schema, stored)['rows'] == [{'column': ''}]
        assert resolveConfig(schema, stored)['words'] == ['']

    @pytest.mark.parametrize('in_a_list', [False, True], ids=['setting', 'list'])
    def test_the_rule_the_docs_give_holds_for_every_kind_of_field(self, in_a_list):
        """Empty text is refused exactly where "Empty text" in services-schema.md says, else it arrives as written."""
        kinds = ('string', 'integer', 'number', 'boolean', 'array', 'object', 'secret', 'constant')
        refusing = ({'minLength': 1}, {'pattern': '^[a-z]+$'})
        rules = ({}, {'minLength': 0}, {'pattern': '^[a-z]*$'}, *refusing)
        choices = (None, [['a', 'A'], ['b', 'B']], {'a': {'properties': []}, 'b': {}})
        for kind, default, rule, enum, required in itertools.product(
            kinds, (None, '', 'a'), rules, choices, (False, True)
        ):
            selector = isinstance(enum, dict)
            if selector and kind != 'string':
                continue
            leaf = {'name': 'name', 'type': kind, 'default': default, 'enum': enum, 'required': required, **rule}
            schema = _one(type='array', item={'type': 'object', 'properties': [leaf]}) if in_a_list else _one(**leaf)
            expected = (
                (required and kind not in ('secret', 'constant'))
                or (selector and not in_a_list)
                or (kind == 'string' and not in_a_list and enum is None and default == 'a' and rule in refusing)
            )
            stored = [{'name': ''}] if in_a_list else ''
            arrives = default if kind == 'constant' and not in_a_list else stored
            try:
                assert resolveConfig(schema, {'name': stored})['name'] == arrives, leaf
                refused = False
            except ConfigError:
                refused = True
            assert refused == expected, leaf

    def test_text_in_place_of_a_group_of_fields_is_a_type_error(self):
        """A group, and a list's row of declared fields, hold fields and no text of their own."""
        fields = [{'name': 'topic', 'path': 'name.topic', 'type': 'string'}]
        with pytest.raises(ConfigError, match='"name" must be a group of settings'):
            resolveConfig(
                {'protocol': 'x://', 'title': 'X', 'properties': [{'name': 'name', 'properties': fields}]}, {'name': ''}
            )
        with pytest.raises(ConfigError, match=r'"name\[0\]" expects object, got str'):
            resolveConfig(_one(type='array', item={'type': 'object', 'properties': fields}), {'name': ['']})


class TestNullInAList:
    """A null is no element of a list whose items are declared (R03-C01-06-b1)."""

    @pytest.mark.parametrize(
        'item',
        [
            {'type': 'string'},
            {'type': 'integer'},
            {'type': 'boolean'},
            {'type': 'object'},
            {'type': 'array', 'item': {'type': 'string'}},
            {'type': 'object', 'properties': [{'name': 'topic', 'type': 'string'}]},
            {'type': 'string', 'required': True},
        ],
        ids=['string', 'integer', 'boolean', 'object', 'array', 'fields', 'required'],
    )
    def test_refused_naming_its_place(self, item):
        """Before: it reached the node, which dropped the request or failed with Python's own text."""
        schema = _one(type='array', item=item)
        with pytest.raises(ConfigError) as refused:
            resolveConfig(schema, {'name': [None, None]})
        assert '"name[0]" needs a value' in str(refused.value)
        assert '"name[1]" needs a value' in str(refused.value)

        view = resolveConfig(schema, {}).restricted(refuse_params=True)
        with pytest.raises(ConfigError) as refused:
            view.overlay({'name': [None]})
        assert refused.value.problems == {'name': '"name[0]" needs a value'}

    def test_a_list_inside_a_list(self):
        """Each level names its own place."""
        schema = _one(type='array', item={'type': 'array', 'item': {'type': 'string'}})
        with pytest.raises(ConfigError, match=r'"name\[1\]\[0\]" needs a value'):
            resolveConfig(schema, {'name': [['a'], [None]]})

    @pytest.mark.parametrize('item', [None, {}, {'type': 'auto'}, {'type': 'null'}])
    def test_items_of_no_declared_kind_are_not_judged(self, item):
        """Nothing says what they hold."""
        leaf = {'type': 'array'} if item is None else {'type': 'array', 'item': item}
        assert resolveConfig(_one(**leaf), {'name': [None]})['name'] == [None]

    def test_a_null_for_the_whole_list_is_not_set(self):
        """As for every setting."""
        schema = _one(type='array', item={'type': 'string'}, default=['a'])
        assert list(resolveConfig(schema, {'name': None})['name']) == ['a']
        view = resolveConfig(schema, {}).restricted(refuse_params=True)
        assert list(view.overlay({'name': None})['name']) == ['a']

    def test_a_null_member_of_a_row_is_not_set(self):
        """A row may leave an optional member out."""
        item = {'type': 'object', 'properties': [{'name': 'topic', 'type': 'string'}]}
        assert resolveConfig(_one(type='array', item=item), {'name': [{'topic': None}]})['name'] == [{'topic': None}]


# ==== A schema that names the form of a value =================================


class TestPattern:
    """``pattern`` is enforced, so a setting its own schema refuses no longer resolves."""

    def test_a_value_the_pattern_refuses_is_refused(self):
        with pytest.raises(ConfigError, match=r'"prefix" must have the form') as refused:
            resolveConfig(PATTERNED, {'prefix': 'no-colon-at-the-end'})
        # The pattern is named, the value never: it is the schema's and safe to print, while a
        # secret pasted into the wrong field must not be -- the rule the bounds already follow
        assert 'no-colon-at-the-end' not in str(refused.value)

    def test_a_value_the_pattern_accepts_resolves(self):
        assert resolveConfig(PATTERNED, {'prefix': 'tenant:'})['prefix'] == 'tenant:'

    def test_the_default_is_held_to_it_too(self):
        # Nothing stored: the default resolves, and it matches its own pattern
        assert resolveConfig(PATTERNED, {})['prefix'] == 'rr:'

    def test_an_empty_value_is_not_a_form_problem(self):
        # Empty text is held to the form only where the setting has a default (TestEmptyText); whether a
        # value is needed is what `required` is about
        assert resolveConfig(PATTERNED, {'note': ''})['note'] == ''

    def test_a_placeholder_is_held_to_the_form_as_written(self):
        # Nothing fills a ${...} value, so it is checked as the text it is, and this one is not the form
        with pytest.raises(ConfigError, match=r'"prefix" must have the form'):
            resolveConfig(PATTERNED, {'prefix': '${ROCKETRIDE_PREFIX}'})

    def test_a_pattern_that_does_not_compile_refuses_nothing(self):
        # The schema's defect, not the value's. Refusing every save over it would be worse than
        # checking nothing; a test over every shipped schema is what catches it, where it can be
        # fixed. `label`'s pattern is an unterminated character class on purpose.
        label = next(leaf for leaf in PATTERNED['properties'] if leaf['name'] == 'label')
        with pytest.raises(re.error):
            # The control: a fixture that compiles would make this case assert the opposite of
            # what it reads as. '^[a-z(((]$' was used here first and compiles in both engines.
            re.compile(label['pattern'])

        assert resolveConfig(PATTERNED, {'label': 'anything at all'})['label'] == 'anything at all'

    def test_the_form_and_the_length_are_both_reported(self):
        with pytest.raises(ConfigError) as refused:
            resolveConfig(PATTERNED, {'account': 'A'})
        problems = str(refused.value)
        assert 'at least 3 characters' in problems, problems
        assert 'must have the form' in problems, problems

    def test_a_value_longer_than_the_search_limit_is_refused_on_its_length(self):
        """A search costs time in the length of the value, so the length is bounded first.

        ``note`` names no maxLength of its own and its pattern takes a printable value of any
        length, so this is the leaf where the resolver's own limit is the only thing bounding the
        work -- without it, a value of any size would be searched.
        """
        # At the limit, nothing has changed: the value resolves as before
        assert len(resolveConfig(PATTERNED, {'note': 'a' * 1024})['note']) == 1024

        with pytest.raises(ConfigError, match=r'"note" must be at most 1024 characters') as refused:
            resolveConfig(PATTERNED, {'note': 'a' * 1025})

        # The reason is the length and not the form, which is what says the value was never
        # searched: its pattern would have taken it
        assert 'must have the form' not in str(refused.value)

    def test_a_leaf_that_says_its_form_in_words_is_refused_in_those_words(self):
        """A pattern is no answer to give a person: the database nodes' is 737 characters.

        So the refusal prints the leaf's own sentence where it has one, and the pattern stays the
        fallback for a form short enough to read -- `prefix`, which has no sentence, still names
        its pattern, and the case above holds it to that.
        """
        with pytest.raises(ConfigError) as refused:
            resolveConfig(PATTERNED, {'named': 'NotLowerCase'})

        problem = str(refused.value)
        assert '"named" must be lower-case letters, nothing else' in problem, problem
        assert '^[a-z]+$' not in problem, f'the pattern was printed as well as the sentence: {problem}'
        # The value is still never repeated, sentence or not
        assert 'NotLowerCase' not in problem

    def test_a_leaf_that_names_its_own_maxlength_reports_that_length_once(self):
        """The leaf's bound is the search limit, so the length must not be said twice."""
        with pytest.raises(ConfigError) as refused:
            resolveConfig(PATTERNED, {'account': 'a' * 25})

        problems = str(refused.value)
        assert problems.count('at most 24 characters') == 1, problems
        assert 'must have the form' not in problems, problems


def test_array_over_max_items_short_circuits_without_validating_elements():
    """Regression for R09-C07-04-b1: exceeding maxItems fails in O(1) without scanning all elements.

    Counts reads of the elements instead of timing the call: over the cap no element and no
    iteration of the array is touched; at the cap the same counters see the elements validated.
    """
    touched = [0]

    class CountedElement(dict):
        """An object element that counts every read of its fields."""

        def __getitem__(self, key):
            touched[0] += 1
            return super().__getitem__(key)

        def get(self, *args):
            touched[0] += 1
            return super().get(*args)

        def items(self):
            touched[0] += 1
            return super().items()

        def keys(self):
            touched[0] += 1
            return super().keys()

        def __iter__(self):
            touched[0] += 1
            return super().__iter__()

        def __contains__(self, key):
            touched[0] += 1
            return super().__contains__(key)

    class CountedList(list):
        """An array that counts every iteration and indexed read of it."""

        def __iter__(self):
            touched[0] += 1
            return super().__iter__()

        def __getitem__(self, index):
            touched[0] += 1
            return super().__getitem__(index)

    object_array_schema = {
        'properties': [
            {
                'name': 'fields',
                'path': 'fields',
                'type': 'array',
                'maxItems': 32,
                'item': {
                    'type': 'object',
                    'properties': [
                        {'name': 'column', 'type': 'string', 'minLength': 2, 'required': True},
                        {'name': 'type', 'type': 'string', 'enum': ['text', 'number']},
                    ],
                },
            }
        ]
    }
    scalar_array_schema = {
        'properties': [
            {
                'name': 'frames',
                'path': 'frames',
                'type': 'array',
                'maxItems': 10,
                'item': {'type': 'integer', 'minimum': 0},
            }
        ]
    }

    bad_objects = CountedList(CountedElement({'column': 'a', 'type': 'bad', 'extra': 1}) for _ in range(100_000))
    bad_scalars = CountedList(['not-an-int'] * 100_000)

    with pytest.raises(ConfigError) as obj_refused:
        resolveConfig(object_array_schema, {'fields': bad_objects})
    with pytest.raises(ConfigError) as scalar_refused:
        resolveConfig(scalar_array_schema, {'frames': bad_scalars})

    assert str(obj_refused.value) == '"fields" must have at most 32 items'
    assert str(scalar_refused.value) == '"frames" must have at most 10 items'
    assert touched[0] == 0, f'{touched[0]} element reads before the maxItems refusal'

    # At maxItems, element validation still runs as before, and the counters see it
    with pytest.raises(ConfigError, match=r'"fields\[0\]\.column"'):
        resolveConfig(
            object_array_schema, {'fields': [CountedElement({'column': 'a', 'type': 'text'}) for _ in range(32)]}
        )
    assert touched[0] > 0
    touched[0] = 0
    with pytest.raises(ConfigError, match=r'"frames\[0\]"'):
        resolveConfig(scalar_array_schema, {'frames': CountedList(['bad'] * 10)})
    assert touched[0] > 0


def test_array_without_max_items_enforces_default_cap_and_overlay_cap():
    """Regression for R09-C07-04-b2: unbounded array leaves enforce _MAX_ARRAY_ITEMS in resolveConfig and overlay."""
    from rocketlib.config import _MAX_ARRAY_ITEMS

    unbounded_schema = {
        'properties': [
            {
                'name': 'skills',
                'path': 'skills',
                'type': 'array',
                'item': {
                    'type': 'object',
                    'properties': [{'name': 'skillName', 'type': 'string', 'required': True}],
                },
            }
        ],
        'params': [{'field': 'skills'}],
    }

    # At default cap resolves cleanly
    at_cap = [{'skillName': 's'}] * _MAX_ARRAY_ITEMS
    view = resolveConfig(unbounded_schema, {'skills': at_cap})
    assert len(view['skills']) == _MAX_ARRAY_ITEMS

    # Over default cap is refused in O(1)
    over_cap = [{'skillName': 's'}] * (_MAX_ARRAY_ITEMS + 1)
    with pytest.raises(ConfigError, match=f'"skills" must have at most {_MAX_ARRAY_ITEMS} items'):
        resolveConfig(unbounded_schema, {'skills': over_cap})

    # Runtime overlay refuses oversized arrays before deep-copying
    with pytest.raises(ConfigError, match=f'"skills" must have at most {_MAX_ARRAY_ITEMS} items'):
        view.overlay({'skills': [{'skillName': 's'}] * 100_000})


def test_schema_index_tracks_has_reserved_accurately():
    """Regression for R09-C07-04-b2: _Schema.has_reserved distinguishes nodes with and without reserved rules."""
    from rocketlib.config import _index_schema

    plain = {'properties': [{'name': 'name', 'path': 'name', 'type': 'string'}]}
    assert _index_schema(plain).has_reserved is False

    nested_reserved = {
        'properties': [
            {
                'name': 'lanes',
                'path': 'lanes',
                'type': 'array',
                'item': {
                    'type': 'object',
                    'properties': [
                        {
                            'name': 'laneName',
                            'type': 'string',
                            'reserved': {'values': ['metadata'], 'message': '{keys} reserved ({reserved})'},
                        }
                    ],
                },
            }
        ]
    }
    assert _index_schema(nested_reserved).has_reserved is True


def test_resolve_config_caps_problem_count_and_message_size():
    """Regression for R07-C07-03-b1: thousands of unknown keys produce a bounded ConfigError."""
    from rocketlib.config import _MAX_ERROR_CHARS, _MAX_PROBLEMS

    schema = {'properties': [{'name': 'name', 'path': 'name', 'type': 'string'}]}

    # Exact cap emits no truncation marker
    exact_unknown = {f'k{i}': i for i in range(_MAX_PROBLEMS)}
    with pytest.raises(ConfigError) as exact_refused:
        resolveConfig(schema, exact_unknown)
    assert str(exact_refused.value).count('unknown config key') == _MAX_PROBLEMS
    assert 'additional problems omitted' not in str(exact_refused.value)

    many_unknown = {f'k{i}': i for i in range(5000)}
    with pytest.raises(ConfigError) as refused:
        resolveConfig(schema, many_unknown)
    msg = str(refused.value)
    assert msg.count('unknown config key') == _MAX_PROBLEMS
    assert 'additional problems omitted' in msg
    assert len(msg) <= _MAX_ERROR_CHARS + 64

    # Huge single unknown key name is also bounded by _MAX_ERROR_CHARS
    huge_key = {'x' * (_MAX_ERROR_CHARS * 2): 1}
    with pytest.raises(ConfigError) as huge_refused:
        resolveConfig(schema, huge_key)
    assert len(str(huge_refused.value)) <= _MAX_ERROR_CHARS + 64
    assert 'additional problems omitted' in str(huge_refused.value)
