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
    from ai.modules.task.task_convert import convert_component, convert_pipeline

    try:
        # Single-component form (node config panel / IComponentValidatePayload).
        # The engine dispatches on a root-level 'component'; wrapping it hides
        # that key and the engine answers "'pipeline.components' must be an array".
        if 'component' in pipeline and 'components' not in pipeline:
            sent = pipeline['component']
            conversion = None
            if isinstance(sent, dict) and sent.get('provider'):
                conversion = convert_component(sent)
                if conversion.touched:
                    pipeline = {**pipeline, 'component': conversion.pipeline['components'][0]}
                elif not conversion.errors:
                    # A current-shape component the conversion leaves as it is, and does not refuse: the
                    # reply is as before, the engine's own findings only. One it refuses keeps its errors,
                    # as the full form does, since a start would refuse it the same way
                    conversion = None
            data = validatePipeline(pipeline, node_store.custom())
            if isinstance(data, dict) and 'component' in data:
                data = {**data, 'component': sent}
            return response(_with_conversion(data, conversion, single=True))

        # Old-format node config is converted first, as a start converts it,
        # so what is validated is what a start would run
        conversion = convert_pipeline(pipeline) if 'components' in pipeline else None
        if conversion is not None:
            if conversion.touched:
                pipeline = conversion.pipeline
            elif not conversion.errors:
                conversion = None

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
        return response(_with_conversion(data, conversion, single=False))

    except Exception as e:
        return exception(e)


def _with_conversion(data: Any, conversion: Any, *, single: bool) -> Any:
    """
    The reply with what the conversion said, as the DAP validate answers it.

    Args:
        data: The validator's reply (a dict, or anything else as it came).
        conversion: The conversion's result, or None when it changed and said nothing.
        single: The single-component form: ``converted`` is the component, not the pipeline.

    Returns:
        The reply with ``converted`` (what the engine validated) and
        ``conversion`` (the warnings), and the conversion's errors added to
        ``errors``; as given when there was no conversion to report.
    """
    if conversion is None or not isinstance(data, dict):
        return data
    data = {
        **data,
        'converted': conversion.pipeline['components'][0] if single else conversion.pipeline,
        'conversion': list(conversion.warnings),
    }
    if conversion.errors:
        data['errors'] = list(data.get('errors') or []) + list(conversion.errors)
    return data
