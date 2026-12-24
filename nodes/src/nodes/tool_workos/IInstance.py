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
WorkOS tool node instance.

Exposes eight read-only WorkOS lookup tools as ``@tool_function`` methods.
Every call goes through the shared ``WorkOSClient`` built in ``IGlobal`` and
returns the standard ``{success, ...}`` / ``{success, error}`` envelope.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from rocketlib import IInstanceBase, tool_function

from ai.common.utils import normalize_tool_input, require_str

from .IGlobal import IGlobal
from .workos_client import WorkOSAPIError

_ERROR_SCHEMA = {'error': {'type': 'string'}}
_AFTER_SCHEMA = {
    'type': ['string', 'null'],
    'description': 'Pagination cursor from a previous call to fetch the next page.',
}


def _opt_str(args: Dict[str, Any], key: str) -> Optional[str]:
    """Return ``args[key]`` as a stripped string, or ``None`` when absent/empty."""
    value = args.get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _run(op: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
    """Run one tool operation and normalize failures to ``{success: False, error}``."""
    try:
        result = op()
        return {'success': True, **result}
    except (WorkOSAPIError, ValueError) as exc:
        return {'success': False, 'error': str(exc)}


class IInstance(IInstanceBase):
    """Node instance exposing eight read-only WorkOS tools."""

    IGlobal: IGlobal

    def _client(self):
        client = self.IGlobal._workos
        if client is None:
            raise WorkOSAPIError(0, 'not_initialized', 'tool_workos: WorkOS client not initialized', plain=True)
        return client

    @tool_function(
        input_schema={
            'type': 'object',
            'properties': {},
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'ok': {'type': 'boolean'},
                'environment': {'type': 'string'},
                **_ERROR_SCHEMA,
            },
        },
        description=(
            'Verify the WorkOS connection by listing one organization. Returns whether the '
            'API key succeeded and the detected environment (staging, production, or unknown).'
        ),
    )
    def workos_check_connection(self, args):
        """Check connectivity and credentials against WorkOS."""
        normalize_tool_input(args, tool_name='workos_check_connection')
        return _run(lambda: self._client().check_connection())

    @tool_function(
        input_schema={
            'type': 'object',
            'properties': {
                'email': {'type': 'string', 'description': 'Filter users by exact email address.'},
                'organization_id': {
                    'type': 'string',
                    'description': 'Filter users by WorkOS organization ID (required when workos.organizations is set).',
                },
                'limit': {
                    'type': 'integer',
                    'description': 'Maximum users to return (1-100, capped by workos.maxResults).',
                },
                'after': {
                    'type': 'string',
                    'description': 'Pagination cursor from a previous workos_users_search call.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'users': {'type': 'array', 'items': {'type': 'object'}},
                'after': _AFTER_SCHEMA,
                **_ERROR_SCHEMA,
            },
        },
        description=(
            'Search WorkOS AuthKit users by email and/or organization ID. Returns minimal '
            'user fields (id, email, first_name, last_name, email_verified, created_at) and '
            'the next-page cursor. When the node has an organization allowlist configured, '
            'organization_id is required and must be in that allowlist.'
        ),
    )
    def workos_users_search(self, args):
        """Search AuthKit users."""
        args = normalize_tool_input(args, tool_name='workos_users_search')
        return _run(
            lambda: self._client().users_search(
                email=_opt_str(args, 'email'),
                organization_id=_opt_str(args, 'organization_id'),
                limit=args.get('limit'),
                after=_opt_str(args, 'after'),
            )
        )

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['user_id'],
            'properties': {
                'user_id': {'type': 'string', 'description': 'WorkOS user ID (user_...).'},
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'id': {'type': ['string', 'null']},
                'email': {'type': ['string', 'null']},
                'first_name': {'type': ['string', 'null']},
                'last_name': {'type': ['string', 'null']},
                'email_verified': {'type': 'boolean'},
                'created_at': {'type': ['string', 'null']},
                'updated_at': {'type': ['string', 'null']},
                **_ERROR_SCHEMA,
            },
        },
        description=(
            'Fetch a single WorkOS AuthKit user by ID. Returns id, email, first_name, '
            'last_name, email_verified, created_at, and updated_at. When an organization '
            'allowlist is configured, returns the embedded user from the matching membership '
            'when present; otherwise falls back to a point-in-time membership check before '
            'calling GET /user_management/users/{id}.'
        ),
    )
    def workos_user_get(self, args):
        """Get a single AuthKit user by ID."""
        args = normalize_tool_input(args, tool_name='workos_user_get')
        return _run(lambda: self._client().user_get(require_str(args, 'user_id', tool_name='workos_user_get')))

    @tool_function(
        input_schema={
            'type': 'object',
            'properties': {
                'search': {'type': 'string', 'description': 'Search text matching organization names.'},
                'domain': {'type': 'string', 'description': 'Filter organizations by domain name.'},
                'limit': {
                    'type': 'integer',
                    'description': 'Maximum organizations to return (1-100, capped by workos.maxResults).',
                },
                'after': {
                    'type': 'string',
                    'description': 'Pagination cursor from a previous workos_organizations_list call.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'organizations': {'type': 'array', 'items': {'type': 'object'}},
                'after': _AFTER_SCHEMA,
                **_ERROR_SCHEMA,
            },
        },
        description=(
            'List WorkOS organizations with optional name search or domain filter. Returns '
            'only id, name, and domains[] (omitting verification tokens and metadata), '
            'scoped to the configured organization allowlist when set.'
        ),
    )
    def workos_organizations_list(self, args):
        """List organizations."""
        args = normalize_tool_input(args, tool_name='workos_organizations_list')
        return _run(
            lambda: self._client().organizations_list(
                search=_opt_str(args, 'search'),
                domain=_opt_str(args, 'domain'),
                limit=args.get('limit'),
                after=_opt_str(args, 'after'),
            )
        )

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['user_id'],
            'properties': {
                'user_id': {'type': 'string', 'description': 'WorkOS user ID (user_...).'},
                'after': {
                    'type': 'string',
                    'description': 'Pagination cursor from a previous workos_user_memberships call.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'memberships': {'type': 'array', 'items': {'type': 'object'}},
                'after': _AFTER_SCHEMA,
                **_ERROR_SCHEMA,
            },
        },
        description=(
            'List the organizations a WorkOS user belongs to, returning organization_id, '
            'organization_name, role, and status. Results are filtered to the configured '
            'organization allowlist when set.'
        ),
    )
    def workos_user_memberships(self, args):
        """List organization memberships for a user."""
        args = normalize_tool_input(args, tool_name='workos_user_memberships')
        return _run(
            lambda: self._client().user_memberships(
                require_str(args, 'user_id', tool_name='workos_user_memberships'),
                after=_opt_str(args, 'after'),
            )
        )

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['organization_id'],
            'properties': {
                'organization_id': {'type': 'string', 'description': 'WorkOS organization ID (org_...).'},
                'status': {
                    'type': 'string',
                    'enum': ['active', 'inactive', 'pending'],
                    'description': 'Optional membership status filter (active, inactive, or pending).',
                },
                'limit': {
                    'type': 'integer',
                    'description': 'Maximum members to return (1-100, capped by workos.maxResults).',
                },
                'after': {
                    'type': 'string',
                    'description': 'Pagination cursor from a previous workos_organization_members call.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'members': {'type': 'array', 'items': {'type': 'object'}},
                'after': _AFTER_SCHEMA,
                **_ERROR_SCHEMA,
            },
        },
        description=(
            'List members of a WorkOS organization with optional status filter (active, '
            'inactive, or pending). Returns user_id, email, role, and status. Returns an '
            'empty list if organization_id is outside the configured allowlist.'
        ),
    )
    def workos_organization_members(self, args):
        """List members of an organization."""
        args = normalize_tool_input(args, tool_name='workos_organization_members')
        return _run(
            lambda: self._client().organization_members(
                require_str(args, 'organization_id', tool_name='workos_organization_members'),
                status=_opt_str(args, 'status'),
                limit=args.get('limit'),
                after=_opt_str(args, 'after'),
            )
        )

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['directory_id'],
            'properties': {
                'directory_id': {'type': 'string', 'description': 'WorkOS Directory Sync ID (directory_...).'},
                'email': {'type': 'string', 'description': 'Filter directory users by email address.'},
                'limit': {
                    'type': 'integer',
                    'description': 'Maximum directory users to return (1-100, capped by workos.maxResults).',
                },
                'after': {
                    'type': 'string',
                    'description': 'Pagination cursor from a previous workos_directory_users call.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'users': {'type': 'array', 'items': {'type': 'object'}},
                'after': _AFTER_SCHEMA,
                **_ERROR_SCHEMA,
            },
        },
        description=(
            'List users provisioned in a WorkOS Directory Sync directory. Returns minimal '
            'fields (id, email, state, groups). When an organization allowlist is set, '
            'directories belonging to other organizations return an empty list. Note: WorkOS '
            'marks GET /directory_users deprecated and returns groups empty by default for '
            'teams created on or after 2026-05-01; groups is null when omitted and an empty '
            'list does not prove the user has no group memberships.'
        ),
    )
    def workos_directory_users(self, args):
        """List users in a Directory Sync directory."""
        args = normalize_tool_input(args, tool_name='workos_directory_users')
        return _run(
            lambda: self._client().directory_users(
                require_str(args, 'directory_id', tool_name='workos_directory_users'),
                email=_opt_str(args, 'email'),
                limit=args.get('limit'),
                after=_opt_str(args, 'after'),
            )
        )

    @tool_function(
        input_schema={
            'type': 'object',
            'properties': {
                'organization_id': {'type': 'string', 'description': 'Filter SSO connections by organization ID.'},
                'domain': {'type': 'string', 'description': 'Filter SSO connections by domain.'},
                'limit': {
                    'type': 'integer',
                    'description': 'Maximum connections to return (1-100, capped by workos.maxResults).',
                },
                'after': {
                    'type': 'string',
                    'description': 'Pagination cursor from a previous workos_sso_connections call.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'connections': {'type': 'array', 'items': {'type': 'object'}},
                'after': _AFTER_SCHEMA,
                **_ERROR_SCHEMA,
            },
        },
        description=(
            'List WorkOS SSO connections filtered by organization ID and/or domain. Returns '
            'id, name, type, and state. Filtered to the configured organization allowlist '
            'when set.'
        ),
    )
    def workos_sso_connections(self, args):
        """List SSO connections."""
        args = normalize_tool_input(args, tool_name='workos_sso_connections')
        return _run(
            lambda: self._client().sso_connections(
                organization_id=_opt_str(args, 'organization_id'),
                domain=_opt_str(args, 'domain'),
                limit=args.get('limit'),
                after=_opt_str(args, 'after'),
            )
        )
