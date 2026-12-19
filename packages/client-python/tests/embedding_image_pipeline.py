"""
Minimal pipeline for E2E testing of the embedding_image node.

Use with or without --modelserver:
  - Without: model runs locally in the server process.
  - With: model runs on the model server (proxy).

Usage:
    from embedding_image_pipeline import get_embedding_image_pipeline

    pipeline = get_embedding_image_pipeline()
    result = await client.use(pipeline=pipeline)
    # Send a document with page_content = base64 image (e.g. data:image/png;base64,...)
"""

from typing import Dict, Any


def get_embedding_image_pipeline() -> Dict[str, Any]:
    """
    Minimal pipeline: webhook -> embedding_image -> response.

    Validates embedding_image node E2E (local or via model server).
    Client should send JSON body with documents containing page_content as base64 image.
    """
    return {
        'schema': 2,
        'components': [
            {
                'id': 'webhook_1',
                'provider': 'rocketride.webhook',
                'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
            },
            {
                'id': 'embedding_image_1',
                'provider': 'rocketride.embedding_image',
                'config': {'profile': 'openai-patch16'},
                'input': [{'lane': 'documents', 'from': 'webhook_1'}],
            },
            {
                'id': 'response_1',
                'provider': 'rocketride.response',
                'config': {'lanes': []},
                'input': [{'lane': 'documents', 'from': 'embedding_image_1'}],
            },
        ],
        'source': 'webhook_1',
        'project_id': 'e612b741-748c-4b35-a8b7-186797a8ea42',
    }
