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

"""
Resolved-schema fixtures in the shape the engine emits (plan §5.6.1 / §5.1).

Every leaf carries a dotted ``path``; a selector is an enum keyed by value whose
branches resolve at the selector's own level; a leaf referenced by the identical
specifier in every branch is hoisted (its ``path`` is the parent's, and it is
still emitted inside each branch); ``params`` is the flat list of
self-contained descriptors for the ``param``-flagged leaves (the engine strips
the flag from the leaf itself, so the descriptors are the one record of it);
``capabilities`` is the PROTOCOL_CAPS int bitmask.
"""

from __future__ import annotations

from typing import Any, Dict

#: PROTOCOL_CAPS bits as the engine emits them in the resolved schema (apLib/url/Url.hpp).
CAP_NETWORK = 1 << 3
CAP_INVOKE = 1 << 10
CAP_GPU = 1 << 12


def _leaf(name: str, path: str, **members: Any) -> Dict[str, Any]:
    """Build one leaf descriptor."""
    return {'name': name, 'path': path, **members}


# ==== Exclusive bounds: what tool_redis's timeouts actually declare ===========

#: Both of tool_redis's timeouts carry `exclusiveMinimum: 0` and `maximum: 120`, and nothing
#: enforced the exclusive half -- a connect timeout of 0 resolved and reached the client. The
#: fixture mirrors that shape, and adds an exclusive MAXIMUM, which no shipped schema uses yet;
#: a bound that is only read when some schema happens to use it is a bound nobody is checking.
EXCLUSIVE: Dict[str, Any] = {
    'type': 'object',
    'properties': [
        _leaf('timeout', 'timeout', type='number', default=3.0, exclusiveMinimum=0, maximum=120),
        _leaf('ratio', 'ratio', type='number', default=0.5, minimum=0, exclusiveMaximum=1),
        _leaf('tries', 'tries', type='integer', default=1, exclusiveMinimum=0),
    ],
}


# ==== Google Workspace: selector + hoisted leaf ==============================

#: `access` is referenced by the identical specifier in both branches, so the
#: engine hoists it to the root path and still emits it inside each branch.
_ACCESS = _leaf(
    'access',
    'access',
    type='string',
    title='Access',
    default='readonly',
    enum=[['readonly', 'Read only'], ['readwrite', 'Read and write']],
)

GOOGLE_WORKSPACE: Dict[str, Any] = {
    'title': 'Google Workspace',
    'protocol': 'tool_google_workspace://',
    'capabilities': CAP_INVOKE,
    'properties': [
        _leaf('type', 'type', type='constant', default='tool_google_workspace'),
        {
            'name': 'authType',
            'path': 'authType',
            'type': 'string',
            'title': 'Authentication',
            'default': 'service',
            'enum': {
                'service': {
                    'title': 'Service account',
                    'properties': [
                        _leaf(
                            'customerId',
                            'service.customerId',
                            type='string',
                            title='Customer id',
                            default='my_customer',
                        ),
                        _leaf('adminEmail', 'service.adminEmail', type='string', title='Admin email', required=True),
                        _leaf('serviceKey', 'service.serviceKey', type='string', title='Service key', secret=True),
                        _ACCESS,
                    ],
                },
                'user': {
                    'title': 'User sign-in',
                    'properties': [
                        _leaf('userAuth', 'user.userAuth', type='oauth2', title='Google account'),
                        _ACCESS,
                    ],
                },
            },
        },
    ],
    'params': [],
}


# ==== Qdrant-like: nested selector, branch-specific leaves ===================

QDRANT: Dict[str, Any] = {
    'title': 'Qdrant',
    'protocol': 'store_qdrant://',
    'capabilities': CAP_NETWORK,
    'properties': [
        _leaf('type', 'type', type='constant', default='store_qdrant'),
        {
            'name': 'mode',
            'path': 'mode',
            'type': 'string',
            'default': 'cloud',
            'enum': {
                'cloud': {
                    'properties': [
                        _leaf('host', 'cloud.host', type='string', default='https://cloud.qdrant.io'),
                        {
                            'name': 'auth',
                            'path': 'cloud.auth',
                            'type': 'string',
                            'default': 'apikey',
                            'enum': {
                                'apikey': {
                                    'properties': [_leaf('key', 'cloud.apikey.key', type='string', minLength=4)]
                                },
                                'token': {'properties': [_leaf('token', 'cloud.token.token', type='string')]},
                            },
                        },
                    ],
                },
                'local': {
                    'properties': [
                        _leaf('host', 'local.host', type='string', default='localhost'),
                        _leaf('port', 'local.port', type='integer', default=6333, minimum=1, maximum=65535),
                    ],
                },
            },
        },
        _leaf('score', 'score', type='number', default=0.7, minimum=0, maximum=1),
        _leaf('collection', 'collection', type='string', default='documents'),
    ],
    'params': [],
}


# ==== Patterned: leaves whose schema asks for a form ========================

#: A node whose schema names the form of a value, which the resolver now holds it to. The
#: ``prefix`` leaf's pattern is the shape a real one has (``tool_redis``'s key prefix); ``label``
#: carries a pattern that does not compile, which is a schema defect and must not refuse a save.
PATTERNED: Dict[str, Any] = {
    'title': 'Patterned',
    'protocol': 'patterned://',
    'properties': [
        _leaf('type', 'type', type='constant', default='patterned'),
        _leaf('prefix', 'prefix', type='string', default='rr:', pattern='^[A-Za-z0-9:_-]{0,127}:$'),
        _leaf('account', 'account', type='string', pattern='^[a-z0-9]{3,24}$', minLength=3, maxLength=24),
        _leaf('note', 'note', type='string', default='', pattern='^[ -~]*$'),
        # A leaf that says its form in words. The database nodes' scope pattern is 737 characters,
        # so the pattern is no answer to give a person; this is the shape that carries a sentence.
        _leaf(
            'named',
            'named',
            type='string',
            pattern='^[a-z]+$',
            patternDescription='must be lower-case letters, nothing else',
        ),
        # An unterminated character class: a pattern neither engine can compile. Parentheses would
        # NOT do -- '^[a-z(((]$' compiles in both, because a parenthesis inside a class is a
        # literal, and a fixture that compiles would test the opposite of what it says.
        _leaf('label', 'label', type='string', default='x', pattern='^[a-z$'),
        _leaf('count', 'count', type='integer', default=1, minimum=0),
    ],
}


# ==== Depth estimate: a param, an env-valued key, a group ====================

DEPTH_ESTIMATE: Dict[str, Any] = {
    'title': 'Depth estimate',
    'protocol': 'depth_estimate://',
    'capabilities': CAP_GPU,
    'properties': [
        _leaf('type', 'type', type='constant', default='depth_estimate'),
        _leaf('model', 'model', type='string', default='depth-anything-v2'),
        _leaf('revision', 'revision', type='string', default='main'),
        _leaf('maxEdge', 'maxEdge', type='integer', default=640, minimum=64, maximum=4096),
        _leaf('apikey', 'apikey', type='string', default='${ROCKETRIDE_DEPTH_APIKEY}'),
        {
            'name': 'tuning',
            'properties': [
                _leaf('threads', 'tuning.threads', type='integer', default=2, minimum=1),
                _leaf('tags', 'tuning.tags', type='array', default=[], items={'type': 'string'}),
            ],
        },
    ],
    'params': [
        {
            'field': 'maxEdge',
            'type': 'integer',
            'title': 'Max edge',
            'description': 'Longest image side fed to the model.',
            'minimum': 64,
            'maximum': 4096,
            'default': 640,
            'tool': True,
        }
    ],
}


# ==== Detector: a selector param, branch-leaf params, arrays (plan 5.1) =====

#: The hoisted threshold: the identical specifier in every branch.
_CRITICAL = _leaf('criticalThreshold', 'criticalThreshold', type='number', default=3.0, minimum=0.5, maximum=20.0)

#: A selector that is itself a parameter, with branch-specific parameter
#: leaves (two branches name theirs ``sensitivity`` at different paths), a
#: branch-specific leaf that is configuration, a hoisted parameter, a scalar
#: array parameter and an array whose item is a group of fields.
DETECTOR: Dict[str, Any] = {
    'title': 'Detector',
    'protocol': 'detector://',
    'capabilities': 0,
    'properties': [
        _leaf('type', 'type', type='constant', default='detector'),
        {
            'name': 'method',
            'path': 'method',
            'type': 'string',
            'title': 'Method',
            'default': 'z_score',
            'enum': {
                'z_score': {
                    'title': 'Z-Score',
                    'properties': [
                        _leaf('sensitivity', 'z_score.sensitivity', type='number', default=2.0, minimum=0.1),
                        _leaf('windowSize', 'z_score.windowSize', type='integer', default=100, minimum=10),
                        _CRITICAL,
                    ],
                },
                'iqr': {
                    'title': 'IQR',
                    'properties': [
                        _leaf('sensitivity', 'iqr.sensitivity', type='number', default=1.5, minimum=0.1),
                        _leaf('quantiles', 'iqr.quantiles', type='integer', required=True),
                        _CRITICAL,
                    ],
                },
            },
        },
        _leaf('metric', 'metric', type='string', default='value'),
        {
            'name': 'frames',
            'path': 'frames',
            'type': 'array',
            'default': [],
            'item': {'name': 'frame', 'path': 'frames[].frame', 'type': 'integer', 'minimum': 0},
        },
        {
            'name': 'rules',
            'path': 'rules',
            'type': 'array',
            'default': [],
            'item': {
                'name': 'rule',
                'properties': [
                    {'name': 'field', 'path': 'rules[].rule.field', 'type': 'string', 'required': True},
                    {'name': 'limit', 'path': 'rules[].rule.limit', 'type': 'number', 'maximum': 100},
                ],
            },
        },
    ],
    'params': [
        {'field': 'method', 'type': 'string', 'enum': ['z_score', 'iqr'], 'default': 'z_score', 'tool': True},
        {'field': 'criticalThreshold', 'type': 'number', 'default': 3.0, 'tool': True},
        {'field': 'z_score.sensitivity', 'type': 'number', 'default': 2.0, 'tool': True},
        {'field': 'z_score.windowSize', 'type': 'integer', 'default': 100, 'tool': True},
        {'field': 'iqr.sensitivity', 'type': 'number', 'default': 1.5, 'tool': True},
        {'field': 'frames', 'type': 'array', 'default': [], 'tool': False},
        {'field': 'rules', 'type': 'array', 'default': [], 'tool': True},
    ],
}
