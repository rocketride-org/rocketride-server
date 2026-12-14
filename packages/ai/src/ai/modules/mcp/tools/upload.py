# Copyright 2026 Aparavi Software AG. MIT License.
"""``upload_file``: a one-time link that sends files into a pipeline run, with the dropper widget.

This first version issues links from the one-time link issuer on the run tracker
(``registry.issue_upload_nonce``): the link takes one multipart POST into a run the caller can
see, and each upload answers with the next link. File bytes never travel in an MCP message.
"""

from pydantic import BaseModel, ConfigDict, Field

from ..apps import DROPPER_URI
from ..errors import ToolError
from ..functions import upload_link
from ..tooling import Outcome, ToolCall, ToolHints, ToolRegistry

DESCRIPTION = (
    'Get a one-time link that sends files into a pipeline run you started with execute_write '
    '(run_dropper_pipe, or use). POST one file as multipart form data to upload_url, or let the user drop '
    "files in the widget; each upload's answer carries the next link. Never put file bytes in a tool call."
)


class UploadArgs(BaseModel):
    """The arguments ``upload_file`` takes."""

    model_config = ConfigDict(extra='forbid')

    token: str = Field(
        min_length=1, description='The run to send files into: the token run_dropper_pipe or use returned.'
    )


def register(registry: ToolRegistry) -> None:
    """Register ``upload_file``, carrying the dropper widget."""

    @registry.register(
        'upload_file',
        DESCRIPTION,
        UploadArgs,
        hints=ToolHints(
            read_only=False,
            destructive=False,
            open_world=True,
            reason="Issues a link that feeds files into the caller's own run, which spends credits and whose "
            'nodes can reach outside services; it deletes or overwrites nothing.',
        ),
        ui_resource_uri=DROPPER_URI,
        always_load=True,
    )
    async def upload_file(call: ToolCall) -> Outcome:
        token = call.args.token

        async def link(sdk):
            rows = await sdk.get_tasks()
            run = next((row for row in rows or [] if token in (row.get('token'), row.get('address'))), None)
            if run is None or not run.get('token') or not run.get('address'):
                raise ToolError(
                    'NotFound',
                    f'You have no open run {token}.',
                    'Start one with execute_write run_dropper_pipe (or use), then pass the token it returns.',
                )
            return upload_link(sdk, call.tasks, run['token'], run['address'])

        return Outcome({'ok': True, **await call.engine.with_sdk(link)})
