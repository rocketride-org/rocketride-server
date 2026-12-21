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
    the engine's echo of it: the echo is the engine's working copy (it adds a
    source's ``mode`` and ``type``, and an older engine moved secrets out of
    it), so a caller that stored the echo would not hold what it sent. A whole
    pipeline without its format marker (the root ``schema: 2``) is refused; the
    single-component form carries none.

    Args:
        pipeline (Dict[str, Any]): The configuration for the pipeline to validate,
            or the single-component form ``{'version', 'component'}``.
        source (str, optional): Override source component ID.

    Returns:
        ResultBase: A standardized response indicating success or failure.
    """
    from ai.modules.task import node_store
    from ai.modules.task.pipeline import format_marker_problem, without_notes
    from ai.modules.task.types import TaskError

    try:
        # A pipeline sent in its file form ({'pipeline': {...}}) is read inside the wrapper, as the DAP validate reads it
        if isinstance(pipeline.get('pipeline'), dict):
            pipeline = pipeline['pipeline']

        # A note is no node: everything below reads the pipeline without its notes; the reply's pipeline is the
        # caller's own, notes and all
        written = pipeline
        pipeline = without_notes(pipeline)

        # The route authenticates no caller: the nodes it names are the ones the rail serves with no caller (the
        # platform's public nodes); a published node is left out, and the engine names it unknown
        node_store.use(await node_store.resolve(None, pipeline, strict=False))

        # Single-component form (node config panel / IComponentValidatePayload).
        # The engine dispatches on a root-level 'component'; wrapping it hides
        # that key and the engine answers "'pipeline.components' must be an array".
        if 'component' in pipeline and 'components' not in pipeline:
            sent = pipeline['component']
            data = validatePipeline(pipeline, node_store.custom())
            if isinstance(data, dict) and 'component' in data:
                data = {**data, 'component': sent}
            return response(_with_component_problems(data, [sent]))

        # A whole pipeline carries its format marker, as a start requires; the source the request names is the one
        # whose type is checked, since that is the source this validation is for
        problem = format_marker_problem(pipeline, source=source)
        if problem is not None:
            raise TaskError(TaskError.INVALID_ARGUMENT, problem, field='pipeline')

        # Resolve source: explicit param > pipeline field > implied from components
        # (the task's own resolver, which refuses a component or config that is not an object, naming it)
        resolved_source = source or pipeline.get('source', None)
        if not resolved_source:
            from ai.modules.task.pipeline import resolve_implied_source

            resolved_source = resolve_implied_source(pipeline)

        # Build the C++ payload with resolved source and default version
        inner = {**pipeline, 'version': pipeline.get('version', 1)}
        if resolved_source:
            inner['source'] = resolved_source

        data = validatePipeline({'pipeline': inner}, node_store.custom())
        if isinstance(data, dict) and 'pipeline' in data:
            data = {**data, 'pipeline': {**inner, 'components': written.get('components')}}
        return response(
            _with_component_problems(data, pipeline.get('components'), pipeline=pipeline, source=resolved_source)
        )

    except Exception as e:
        return exception(e)


def _with_component_problems(
    data: Any,
    components: Any,
    *,
    pipeline: Optional[Dict[str, Any]] = None,
    source: Optional[str] = None,
) -> Any:
    """
    The validator's reply with what a start refuses in its components added to ``errors``, as the DAP validate adds it.

    Args:
        data: The validator's reply (a dict, or anything else as it came).
        components: The components checked.
        pipeline: Full pipeline dict (omitted for single-component validation).
        source: Resolved source component id, if any.

    Returns:
        The reply, its ``errors`` extended; as given when there is nothing to add.
    """
    from ai.modules.task.component_checks import component_problems, source_endpoint_problems, start_sources

    problems = component_problems(components, structural=False)
    if pipeline is not None:
        measured = [source] if source else start_sources(pipeline)
        problems = problems + source_endpoint_problems(pipeline, measured)
    if not problems or not isinstance(data, dict):
        return data
    return {**data, 'errors': list(data.get('errors') or []) + problems}
