from typing import Any, Dict
from ai.constants import CONST_DEFAULT_WEB_HOST
from ai.web import WebServer, exception, Request, ResultBase, Header, Query, response
from rocketride import RocketRideClient


async def task_Execute(
    request: Request,
    pipeline: Dict[str, Any],
    token: str | None = Query(
        None,
        description=(
            "Optional override of the pipeline-id segment of the task address (the pipeline's project_id); "
            'not a credential'
        ),
    ),
    threads: int = Query(4, ge=1, le=64, description='Optional number of threads to use (1–64)'),
    trace: str = Query(None, description='Optional trace flags for debugging'),
    authorization: str = Header(..., description='Bearer API key in the Authorization header'),
) -> ResultBase:
    """
    Execute a task.

    Args:
        pipeline (Dict[str, Any]): The configuration for the new pipeline.
        token (str, optional): Overrides the pipeline-id segment of the task
            address, exactly as ``use(token=)`` does. The run belongs to the
            authenticated account; this names a pipeline id inside its own
            namespace, which the body's ``project_id`` could name already.
        authorization (str): The API key for authentication, provided in the Authorization header.

    Returns:
        ResultBase: A standardized response indicating success or failure.

    Behavior:
        - Validates the API key.
        - Constructs a unique identifier (`pipeKey`) using the API key and pipeline name.
        - Checks if the pipeline already exists; if so, returns an error response.
        - Instantiates an `ILoader` and initializes it with the pipeline configuration.
        - Stores the pipeline control information in the global `pipes` dictionary.
        - Returns a success response upon successful creation.

    Example Request:
        >>> POST / task
        Headers:
            Authorization: Bearer abc123
        Body:
            {
                "source": "s3://bucket/data",
                "transformations": ["filter", "aggregate"]
            }

    Example Response (Success):
        {
            "status": "OK",
            "data": {
                "token": "xyz"
            }
        }

    Example Response (Failure):
        {
            "status": "Error",
            "error": {
                "message": "Could not execute task"
            }
        }
    """
    client = None

    try:
        # Get our server
        server: WebServer = request.app.state.server

        # Get the port we are serving
        port = server.get_port()

        # Only a loopback-bound (local) engine forwards this process's SDK env.
        # Without env the SDK sends every ROCKETRIDE_* var from os.environ and
        # ./.env on use(), and the engine applies that caller env over the
        # org/team/user secrets -- so on a deployed engine the server's own
        # vars would override a user's same-named secrets. Same rule as MCP.
        # Deferred import: keeps the MCP package off the /task module load.
        from ai.modules.mcp.auth import is_loopback_bind

        local_engine = is_loopback_bind(str(server.config.get('host', CONST_DEFAULT_WEB_HOST)))

        # Create the client
        client = RocketRideClient(
            uri=f'http://localhost:{port}',
            auth=request.state.account.auth,
            env=None if local_engine else {},
        )

        # Connect to the socket interface
        await client.connect()

        # Add any trace flags. A trace that could spell the engine's $ENV[...] macro refuses the run in words on
        # every engine, and on a hosted one so does a trace that is not the engine's own level names
        # (task_engine.CONST_TRACE_LEVELS, comma-separated; task_engine.pipeline_arg_refusal). The engine's start
        # asks again
        args = []
        if trace:
            from ai.modules.task.task_engine import _is_saas_engine, pipeline_arg_refusal, pipeline_args_macro_refusal

            args.append(f'--trace={trace}')
            # args[-1] is the only token: the list is built empty just above and this is its one append, so
            # the hosted check sees everything the self-hosted one does (which reads every token)
            refusal = pipeline_arg_refusal(args[-1]) if _is_saas_engine() else pipeline_args_macro_refusal(args)
            if refusal:
                raise ValueError(refusal)

        # Start the run as the caller; the address comes back in the token slot
        result = await client.use(
            token=token,
            pipeline=pipeline,
            threads=threads,
            args=args,
        )

        # Return the address
        return response({'token': result.get('token', '')})

    except Exception as e:
        return exception(e)

    finally:
        # Always disconnect the client to clean up resources
        if client:
            await client.disconnect()
