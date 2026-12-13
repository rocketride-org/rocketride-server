"""Privileged FGA tuple synchronization for trusted backend processes.

This module is deliberately not registered as an agent tool. The application
must separately authenticate and authorize its administrative workflow and
configure credentials with write permissions only in that trusted process.
"""

from .client import FgaClient, FgaError


class FgaTupleWriter(FgaClient):
    """Write or delete bounded relationship tuples with a separate principal."""

    def write_tuples(self, *, writes=(), deletes=()):
        """Synchronize explicit relationships; the caller controls authorization.

        Do not retry automatically: the caller must reconcile uncertain outcomes.
        This is not an authorization check and never belongs in an agent tool.
        """
        if not isinstance(writes, (list, tuple)) or not isinstance(deletes, (list, tuple)):
            raise ValueError('Writes and deletes must be lists.')
        if not 1 <= len(writes) + len(deletes) <= 50:
            raise ValueError('Provide between one and fifty tuples.')
        for item in (*writes, *deletes):
            if not isinstance(item, dict) or set(item) != {'user', 'relation', 'object'}:
                raise ValueError('Tuple must have user, relation and object.')
            self._validate_values(item['user'], item['relation'], item['object'])
        body = {'authorization_model_id': self._model_id}
        if writes:
            body['writes'] = {'tuple_keys': list(writes)}
        if deletes:
            body['deletes'] = {'tuple_keys': list(deletes)}
        try:
            token = self._token_supplier()
            if not isinstance(token, str) or not token.strip():
                raise FgaError('FGA service authentication failed.')
            import requests

            response = requests.post(
                self._base + '/write',
                headers={'Authorization': 'Bearer ' + token},
                json=body,
                timeout=self._timeout,
                allow_redirects=False,
            )
            if response.status_code not in (200, 204):
                raise FgaError('FGA tuple synchronization failed.')
        except FgaError:
            raise
        except Exception:
            raise FgaError('FGA tuple synchronization unavailable; reconcile before retrying.') from None
