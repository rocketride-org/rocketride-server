from typing import Any, Dict, Optional
from rocketlib import validatePipeline
from ai.web import response, exception, ResultBase, Request


async def pipe_Validate(request: Request, pipeline: Dict[str, Any], source: Optional[str] = None) -> ResultBase:
    """
    Validate a processing pipeline configuration.

    Source resolution follows the same logic as execute:
    1. Explicit ``source`` parameter (if provided)
    2. ``source`` field inside the pipeline config
    3. Implied source: the single component whose config.mode == 'Source'

    The single-component form ``{'version', 'component'}`` is passed through
    unwrapped — the engine dispatches on a root-level ``component`` key
    (#2263). Full pipelines are wrapped in the ``{'pipeline': ...}`` envelope.

    The reply answers the component or pipeline handed to the engine, never
    the engine's echo of it: the echo carries every secret moved into a
    sealed ``secureParameters`` block, which the conversion removes unread at
    the next start, so a caller that stored the echo would lose those values.

    Args:
        pipeline (Dict[str, Any]): The configuration for the pipeline to validate,
            or the single-component form ``{'version', 'component'}``.
        source (str, optional): Override source component ID.

    Returns:
        ResultBase: A standardized response indicating success or failure.
    """
    from ai.modules.task import node_store

    try:
        # Single-component form (node config panel / IComponentValidatePayload).
        # The engine dispatches on a root-level 'component'; wrapping it hides
        # that key and the engine answers "'pipeline.components' must be an array".
        if 'component' in pipeline and 'components' not in pipeline:
            data = validatePipeline(pipeline, node_store.custom())
            if isinstance(data, dict) and 'component' in data:
                data = {**data, 'component': pipeline['component']}
            return response(data)

        # Resolve source: explicit param > pipeline field > implied from components
        resolved_source = source or pipeline.get('source', None)
        if not resolved_source:
            for component in pipeline.get('components', []):
                config = component.get('config', {})
                if config.get('mode', '') == 'Source':
                    if resolved_source is not None:
                        raise ValueError('Pipeline has multiple source components, please specify one explicitly')
                    resolved_source = component.get('id', None)

        # Build the C++ payload with resolved source and default version
        inner = {**pipeline, 'version': pipeline.get('version', 1)}
        if resolved_source:
            inner['source'] = resolved_source

        data = validatePipeline({'pipeline': inner}, node_store.custom())
        if isinstance(data, dict) and 'pipeline' in data:
            data = {**data, 'pipeline': inner}
        return response(data)

    except Exception as e:
        return exception(e)
