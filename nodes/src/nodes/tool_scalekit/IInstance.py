# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Expose the AgentKit operations to pipeline agents."""

from rocketlib import IInstanceBase, tool_function
from ai.common.utils import normalize_tool_input

from .IGlobal import IGlobal


def schema(required, **properties):
    return {
        'type': 'object',
        'properties': {
            'identifier': {'type': 'string', 'description': 'Only effective if identifier overrides are enabled.'},
            **properties,
        },
        'required': required,
    }


_CONNECTION = {'type': 'string', 'description': 'An allowed Scalekit connection name.'}
_RESULT = {
    'type': 'object',
    'properties': {
        'success': {'type': 'boolean'},
        'error': {'type': 'string'},
        'accounts': {'type': 'array', 'items': {'type': 'object'}},
        'tools': {'type': 'array', 'items': {'type': 'object'}},
        'data': {},
        'execution_id': {'type': 'string'},
        'outcome_unknown': {'type': 'boolean'},
        'truncated': {'type': 'boolean'},
        'link': {'type': 'string'},
        'expires_at': {},
        'connection_name': {'type': 'string'},
        'status': {'type': 'string'},
    },
}


class IInstance(IInstanceBase):
    """Expose only calls governed by the control's policy."""

    IGlobal: IGlobal

    def _call(self, operation, args):
        return self.IGlobal.client.run(operation, normalize_tool_input(args, tool_name='scalekit_' + operation))

    @tool_function(
        input_schema=schema([]), output_schema=_RESULT, description='List allowed accounts and their connection status.'
    )
    def scalekit_connections_list(self, args):
        """List allowed accounts and their connection status."""
        return self._call('connections_list', args)

    @tool_function(
        input_schema=schema(['connection_name'], connection_name=_CONNECTION, search={'type': 'string'}),
        output_schema=_RESULT,
        description='List permitted tools and input schemas. Search matches names and descriptions.',
    )
    def scalekit_tools_list(self, args):
        """List permitted tools and input schemas. Search matches names and descriptions."""
        return self._call('tools_list', args)

    @tool_function(
        input_schema=schema(
            ['connection_name', 'tool_name', 'tool_input'],
            connection_name=_CONNECTION,
            tool_name={'type': 'string'},
            tool_input={'type': 'object'},
        ),
        output_schema=_RESULT,
        description=(
            'Run a permitted tool on an active account. Read-only mode is a name-based heuristic '
            '(leading get/list/search/fetch/read token, no send), not a behavior guarantee: '
            'misleadingly named tools can still modify data, and name filters can miss writes '
            'such as mark_as_read if read-only is relaxed or misconfigured. Calls may modify data '
            'when writes are enabled. If outcome_unknown is true, the call may already have '
            'completed; reconcile against the connected app before retrying.'
        ),
    )
    def scalekit_execute(self, args):
        """Run a permitted tool on an active account.

        Read-only mode is a name-based heuristic (leading get/list/search/fetch/read token, no
        send), not a behavior guarantee: misleadingly named tools can still modify data, and name
        filters can miss writes such as mark_as_read if read-only is relaxed or misconfigured.
        Calls may modify data when writes are enabled. If outcome_unknown is true, the call may
        already have completed; reconcile against the connected app before retrying.
        """
        return self._call('execute', args)

    @tool_function(
        input_schema=schema(['connection_name'], connection_name=_CONNECTION),
        output_schema=_RESULT,
        description='If enabled, return a sensitive link in agent context for the configured user only. Other identifiers are refused when overrides are enabled.',
    )
    def scalekit_authorization_link(self, args):
        """If enabled, return a sensitive link in agent context for the configured user only. Other identifiers are refused when overrides are enabled."""
        return self._call('authorization_link', args)
