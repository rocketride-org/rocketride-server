"""Verify that the Auth0 Drive adapter reads only an approved delegated file."""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


node_root = Path(__file__).resolve().parents[2] / 'src'
sys.path.insert(0, str(node_root))
spec = importlib.util.spec_from_file_location('drive_vault_test', node_root / 'nodes/tool_auth0/token_vault/drive.py')
drive = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drive)


@pytest.fixture
def dependencies(monkeypatch):
    from nodes.tool_google_workspace import google_client

    client = Mock()
    monkeypatch.setattr(google_client, 'build_service', Mock(return_value=client))
    monkeypatch.setattr(
        google_client,
        'execute',
        Mock(
            side_effect=[
                {'id': 'Doc_1', 'name': 'Synthetic test', 'mimeType': drive.DOC_MIME, 'trashed': False},
                b'Excerpt',
            ]
        ),
    )
    vault = Mock()

    def exchange(_token, _connection, operation, *, authorize):
        principal = SimpleNamespace(subject='synthetic-employee')
        if not authorize(principal):
            raise RuntimeError('Denied')
        return operation(principal, 'synthetic-provider-token')

    vault.execute.side_effect = exchange
    return vault, Mock(), client, google_client.build_service


def test_export_uses_the_connected_account_and_exact_read_scope(dependencies):
    vault, accounts, service, _ = dependencies
    result = drive.read_connected(
        vault, accounts, 'api', 'my-account', 'selected', 'Doc_1', authorize=lambda _, resource: resource == 'Doc_1'
    )
    accounts.select_unique.assert_called_once_with(
        'api', 'my-account', 'google-oauth2', 'selected', required_scopes=(drive.DRIVE_SCOPE,)
    )
    service.files().export_media.assert_called_once_with(fileId='Doc_1', mimeType='text/plain')
    service.close.assert_called_once()
    assert result == {'title': 'Synthetic test', 'text': 'Excerpt'}


def test_denied_file_never_builds_a_drive_service(dependencies):
    vault, accounts, _, build_service = dependencies
    with pytest.raises(drive.DriveAccessError):
        drive.read_connected(vault, accounts, 'api', 'my-account', 'selected', 'Doc_1', authorize=lambda *_: False)
    build_service.assert_not_called()
    accounts.select_unique.assert_not_called()
