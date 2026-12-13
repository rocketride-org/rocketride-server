"""Trusted read-only Drive adapter for a user-owned Vault connection."""

import json
import re


DRIVE_SCOPE = 'https://www.googleapis.com/auth/drive.readonly'
DOC_MIME = 'application/vnd.google-apps.document'


class DriveAccessError(RuntimeError):
    """A sanitized authorization or Drive failure."""


def read_connected(vault, accounts, api_token, account_token, account_id, file_id, *, authorize):
    """Read one approved text file with the verified employee's delegated grant."""
    if not isinstance(file_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,150}', file_id):
        raise ValueError('Invalid Drive file ID.')
    connection = 'google-oauth2'

    def permitted(principal):
        if authorize(principal, file_id) is not True:
            return False
        accounts.select_unique(api_token, account_token, connection, account_id, required_scopes=(DRIVE_SCOPE,))
        return True

    def read(_principal, provider_token):
        from nodes.tool_google_workspace import google_client

        profile = google_client.GoogleService(product='Google Drive', api='drive', version='v3')
        config = {'userToken': json.dumps({'access_token': provider_token, 'scope': DRIVE_SCOPE})}
        service = google_client.build_service(profile, 'user', config, [DRIVE_SCOPE])
        try:
            files = service.files()
            metadata = google_client.execute(
                profile, files.get(fileId=file_id, fields='id,name,mimeType,trashed', supportsAllDrives=True)
            )
            if metadata.get('id') != file_id or metadata.get('trashed') is not False:
                raise DriveAccessError('Drive file is unavailable.')
            mime = metadata.get('mimeType')
            if mime == DOC_MIME:
                request = files.export_media(fileId=file_id, mimeType='text/plain')
            elif mime == 'text/plain':
                request = files.get_media(fileId=file_id, supportsAllDrives=True)
            else:
                raise DriveAccessError('Drive file must be a Google Doc or plain text.')
            binary = google_client.execute(profile, request, binary=True)
            return {'title': metadata['name'], 'text': binary[:65536].decode('utf-8-sig', errors='replace')}
        finally:
            service.close()

    try:
        return vault.execute(api_token, connection, read, authorize=permitted)
    except Exception:
        raise DriveAccessError('Drive request failed or is not authorized.') from None
