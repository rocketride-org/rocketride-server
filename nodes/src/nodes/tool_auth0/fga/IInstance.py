"""Read-only FGA relationship checks for trusted pipeline operators."""

from rocketlib import IInstanceBase, tool_function

from .client import FgaError


_ID = {'type': 'string', 'minLength': 1, 'maxLength': 512}
_CHECK = {
    'type': 'object',
    'required': ['subject', 'relation', 'resource'],
    'properties': {'subject': _ID, 'relation': _ID, 'resource': _ID},
    'additionalProperties': False,
}


def _result_schema(properties):
    """Describe both the common error fields and the successful payload."""
    return {'type': 'object', 'properties': {'success': {'type': 'boolean'}, 'error': {'type': 'string'}, **properties}}


def _schema(required, properties):
    return {'type': 'object', 'required': required, 'properties': properties, 'additionalProperties': False}


def _arguments(args, required, optional=()):
    if not isinstance(args, dict) or not set(required) <= set(args) or set(args) - set(required) - set(optional):
        raise ValueError('Invalid FGA input.')
    return args


class IInstance(IInstanceBase):
    """Expose relationship checks without exposing administrative mutation."""

    @tool_function(
        input_schema=_CHECK,
        output_schema={
            'type': 'object',
            'properties': {'success': {'type': 'boolean'}, 'allowed': {'type': 'boolean'}, 'error': {'type': 'string'}},
        },
        description=(
            'Check a relationship in the configured FGA store. This is an administrative query, not proof of '
            'the caller identity and not mandatory authorization. Use only in a trusted pipeline.'
        ),
    )
    def fga_check(self, args):
        """Return a decision only if the FGA service supplied a valid one."""
        try:
            if not isinstance(args, dict) or set(args) != {'subject', 'relation', 'resource'}:
                raise ValueError('Invalid check input.')
            client = self.IGlobal.client
            if client is None:
                raise FgaError('FGA client is unavailable.')
            allowed = client.check(subject=args['subject'], relation=args['relation'], resource=args['resource'])
            return {'success': True, 'allowed': allowed}
        except ValueError:
            return {'success': False, 'error': 'Invalid check input.'}
        except FgaError:
            return {'success': False, 'error': 'FGA authorization service failed.'}

    def _query(self, action):
        try:
            if self.IGlobal.client is None:
                raise FgaError('FGA client is unavailable.')
            return {'success': True, **action(self.IGlobal.client)}
        except (ValueError, TypeError, KeyError):
            return {'success': False, 'error': 'Invalid FGA input.'}
        except FgaError:
            return {'success': False, 'error': 'FGA authorization service failed.'}

    @tool_function(
        input_schema=_schema(
            ['checks'],
            {
                'checks': {'type': 'array', 'minItems': 1, 'maxItems': 50, 'items': _CHECK},
                'native': {'type': 'boolean'},
            },
        ),
        output_schema=_result_schema(
            {'results': {'type': 'array', 'items': {'type': 'object', 'properties': {'allowed': {'type': 'boolean'}}}}}
        ),
        description='Check up to 50 relationships; native selects the provider batch API. Any error aborts all results.',
    )
    def fga_batch_check(self, args):
        """Check a bounded set with no partial success on service errors."""

        def run(client):
            data = _arguments(args, ['checks'], ['native'])
            checks = data['checks']
            if not isinstance(checks, list) or not 1 <= len(checks) <= 50:
                raise ValueError('Invalid checks.')
            if type(data.get('native', False)) is not bool:
                raise ValueError('Invalid batch mode.')
            if data.get('native', False):
                return {'results': [{'allowed': allowed} for allowed in client.batch_check(checks)]}
            result = []
            for item in checks:
                item = _arguments(item, ['subject', 'relation', 'resource'])
                result.append({'allowed': client.check(**item)})
            return {'results': result}

        return self._query(run)

    @tool_function(
        input_schema=_schema(
            ['subject', 'relation', 'resource_type'], {'subject': _ID, 'relation': _ID, 'resource_type': _ID}
        ),
        output_schema=_result_schema({'objects': {'type': 'array', 'items': {'type': 'string'}}}),
        description='List objects related to a subject using the configured authorization model.',
    )
    def fga_list_objects(self, args):
        def run(client):
            data = _arguments(args, ['subject', 'relation', 'resource_type'])
            return {'objects': client.list_objects(**data)}

        return self._query(run)

    @tool_function(
        input_schema=_schema(
            ['resource_type', 'resource_id', 'relation', 'user_type'],
            {'resource_type': _ID, 'resource_id': _ID, 'relation': _ID, 'user_type': _ID},
        ),
        output_schema=_result_schema({'users': {'type': 'array', 'items': {'type': 'object'}}}),
        description='List users related to an object using the configured authorization model.',
    )
    def fga_list_users(self, args):
        def run(client):
            data = _arguments(args, ['resource_type', 'resource_id', 'relation', 'user_type'])
            return {'users': client.list_users(**data)}

        return self._query(run)

    @tool_function(
        input_schema=_schema(
            ['resource'], {'resource': _ID, 'continuation_token': {'type': 'string', 'maxLength': 5120}}
        ),
        output_schema=_result_schema({'tuples': {'type': 'array'}, 'continuation_token': {'type': 'string'}}),
        description='Read one page of explicit tuples for a resource; this is not an effective access check.',
    )
    def fga_read_tuples(self, args):
        def run(client):
            data = _arguments(args, ['resource'], ['continuation_token'])
            return client.read_tuples(data['resource'], continuation_token=data.get('continuation_token', ''))

        return self._query(run)

    @tool_function(
        input_schema=_schema([], {}),
        output_schema=_result_schema({'model': {'type': 'object'}}),
        description='Retrieve the configured authorization model.',
    )
    def fga_get_model(self, args):
        def run(client):
            _arguments(args, [])
            return {'model': client.get_model()}

        return self._query(run)

    @tool_function(
        input_schema=_schema([], {'continuation_token': {'type': 'string', 'maxLength': 5120}}),
        output_schema=_result_schema(
            {'authorization_models': {'type': 'array'}, 'continuation_token': {'type': 'string'}}
        ),
        description='List one page of authorization models in the configured store.',
    )
    def fga_list_models(self, args):
        def run(client):
            data = _arguments(args, [], ['continuation_token'])
            return client.list_models(continuation_token=data.get('continuation_token', ''))

        return self._query(run)
