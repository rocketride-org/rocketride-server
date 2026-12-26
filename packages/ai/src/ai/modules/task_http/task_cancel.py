from ai.web import WebServer, exception, response, Request, Query, Header, ResultBase
from rocketride import RocketRideClient
from .task_data import _connected_client


async def task_Cancel(
    request: Request,
    token: str = Query(..., description='Token returned from task execute'),
    authorization: str = Header(..., description='Bearer API key'),
) -> ResultBase:
    """
    Cancel a task.

    Args:
        token (str): The task token received from task_Execute.
        authorization (str): API key for authentication.
    """
    try:
        # Get our server
        server: WebServer = request.app.state.server

        # Get the port we are serving
        port = server.get_port()

        # Create the client
        client = RocketRideClient(
            uri=f'http://localhost:{port}',
            auth=request.state.account.auth,
        )

        # Connect to the socket interface
        async with _connected_client(client):
            # Lookup the task
            await client.terminate(token)

        # Return current status
        return response()

    except Exception as e:
        return exception(e)
