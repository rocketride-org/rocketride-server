import asyncio
from typing import Dict, Any
from ai.web import WebServer
from .task_server import TaskServer
from .task_scheduler import TaskScheduler
from .run_log import sweep_spool_root
from .task_home import start_task_home_sweep
from .fetch import handle_fetch, handle_fetch_dir


def initModule(server: WebServer, config: Dict[str, Any]):
    """
    Initialize the module by registering API routes related to pipe management.

    Args:
        server (WebServer): The web server instance where routes will be registered.
        config (Dict[str, Any]): Configuration settings for the module.

    Routes:
        - DELETE `/pipe`: Calls `pipe_Delete` to handle pipe deletion requests.
        - POST `/pipe`: Calls `pipe_Create` to handle pipe creation requests.
        - PUT `/pipe/process`: Calls `pipe_Process` to handle pipe processing requests.

    """
    # Run-log startup hygiene: delete the spool folders of server processes
    # that are gone. Recovery is store-side only, so leftover spool state
    # is never salvaged — this just prevents disk leaks on hosts whose
    # filesystem (unlike a replaced K8s container) survives restarts. A
    # server still running on this machine keeps its spool (its folder is
    # named with its pid, and the sweep skips a running one's).
    sweep_spool_root()

    # The launch homes a previous server left (killed, or a removal that
    # failed): removed once a day old and their server gone, on a daemon
    # thread of their own so the start does not wait (task_home)
    start_task_home_sweep()

    # Create the TaskServer instance
    task_server = TaskServer(server=server, config=config)

    # Store task server in server state for access by other modules if needed
    server.app.state.task = task_server

    # The operator's outbound proxy and CA file, checked before any engine can
    # launch, and the keyring registered
    task_server.read_outbound_setting()

    scheduler = TaskScheduler(task_server)
    server.app.state.scheduler = scheduler
    scheduler.start()

    # The MCP search index: this engine's own address, and the function rows brought up to date
    from . import search_index

    search_index.start(server)

    # The app BUILD WORKER: compiles deployed app source zips into their
    # servable dist/ trees. Lives beside the scheduler (same lifecycle
    # ownership); its startup sweep requeues builds a previous process left
    # in flight. The deploy receipt enqueues through the module singleton.
    from ai.account.app_build import init_worker

    build_worker = init_worker(task_server)
    server.app.state.app_build = build_worker
    build_worker.start()

    async def _shutdown() -> None:
        # The live runs' recordings first: the build worker and the scheduler
        # stop with no bound of their own, and a run in flight must not lose
        # its tail behind them. ONE deadline for the whole stop: the second
        # seal in task_server.shutdown() (for a run the scheduler started
        # meanwhile) spends what is left of it, and never less than a 2 s
        # floor (run_log._STOP_SEAL_FLOOR_SECONDS) once the deadline has
        # passed, so such a run still gets its end; never a fresh bound. No
        # listener restarts behind either seal. A failure never stops the
        # shutdown
        from ai.constants import CONST_LOG_STOP_SEAL_SECONDS
        from ai.modules.task.run_log import end_live_runs, release_process_spool_dirs

        deadline = asyncio.get_running_loop().time() + CONST_LOG_STOP_SEAL_SECONDS
        task_server.stop_listener_restarts()
        try:
            await end_live_runs(deadline=deadline)
        except Exception:
            pass
        await build_worker.shutdown()
        await scheduler.shutdown()
        await task_server.shutdown(seal_deadline=deadline)
        # Every run's tail is stored by now: this process's spool folder goes
        # with it unless a tail the store refused is still in it (the next
        # start's sweep decides about that one)
        release_process_spool_dirs()

    server._user_shutdown = _shutdown

    # Register our routes - authentication handled in listen() before accepting
    server.add_socket('/task/service', task_server.listen, public=True)

    # Presigned file fetch — public route because auth is in the JWT token
    server.add_route('/task/fetch', handle_fetch, ['GET'], public=True)

    # Directory-capability fetch for multi-file app bundles: the token rides
    # the PATH so relative chunk requests derived from remoteEntry.js inherit
    # it automatically (see fetch.handle_fetch_dir). Auth is in the JWT.
    server.add_route('/task/fetch/{token}/{subpath:path}', handle_fetch_dir, ['GET'], public=True)
