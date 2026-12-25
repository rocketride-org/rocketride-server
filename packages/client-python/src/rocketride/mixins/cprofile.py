# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
CProfile Mixin for RocketRide Client.

Provides methods to start/stop cProfile profiling sessions on the server
process or on pipeline engine subprocesses, and retrieve pstats reports.

Usage:
    # Profile the server process
    result = await client.cprofile_start(session='my_test')
    # ... do work ...
    result = await client.cprofile_stop()
    report = await client.cprofile_report()
    print(report['report'])

    # Profile a specific pipeline
    result = await client.cprofile_start(target='acme.docBrain.parsePDF', session='pipeline_test')
"""

from typing import Any, Dict, Optional
from ..core import DAPClient


# =============================================================================
# CPROFILE MIXIN
# =============================================================================


class CProfileMixin(DAPClient):
    """
    Provides cProfile process profiling for the RocketRide client.

    This mixin adds cprofile_start(), cprofile_stop(), cprofile_status(),
    cprofile_report(), cprofile_report_tree() and cprofile_threads() methods
    that send rrext_cprofile_* DAP commands.
    Each method accepts an optional ``target`` parameter: when None, the
    server process itself is profiled; when a task token, the corresponding
    pipeline's engine subprocess is profiled via the server's proxy.

    This is automatically included when you use RocketRideClient.
    """

    def __init__(self, **kwargs):
        """Initialize cProfile mixin."""
        super().__init__(**kwargs)

    async def cprofile_start(self, target: Optional[str] = None, session: Optional[str] = None) -> Dict[str, Any]:
        """
        Start a cProfile profiling session.

        Args:
            target: Task token to profile a pipeline subprocess, or None
                    to profile the server process itself.
            session: Optional human-readable name for the session.

        Returns:
            Dict with status 'started', session name, owner, and start_time.
            If a session is already active, the dict has status 'error', a
            message and the current owner instead; nothing is raised.

        Raises:
            RuntimeError: If the caller lacks task.control, or ``target`` is
                not a task the caller may control.

        Example:
            result = await client.cprofile_start(session='load_test')
            if result['status'] == 'error':
                print(result['message'])
            else:
                print(f"Started: {result['session']}")
        """
        # Build arguments — only include non-None values
        args: Dict[str, Any] = {}
        if target:
            args['target'] = target
        if session:
            args['session'] = session
        return await self.call('rrext_cprofile_start', **args)

    async def cprofile_stop(self, target: Optional[str] = None, session: Optional[str] = None) -> Dict[str, Any]:
        """
        Stop the active cProfile profiling session.

        Args:
            target: Task token if profiling a pipeline, or None for server.
            session: Optional expected session name; when provided, the server
                refuses to stop a different active session.

        Returns:
            Dict with status, session name, and runtime.  With no active
            session, or a server-process session another connection started,
            the dict has status 'error' and a message instead; nothing is
            raised.

        Raises:
            RuntimeError: If the caller lacks task.control, or ``target`` is
                not a task the caller may control.

        Example:
            result = await client.cprofile_stop()
            if result['status'] != 'error':
                print(f"Ran for {result['runtime']:.2f}s")
        """
        args: Dict[str, Any] = {}
        if target:
            args['target'] = target
        if session:
            args['session'] = session
        return await self.call('rrext_cprofile_stop', **args)

    async def cprofile_status(self, target: Optional[str] = None) -> Dict[str, Any]:
        """
        Get the current cProfile profiling status.

        Args:
            target: Task token if querying a pipeline, or None for server.

        Returns:
            Dict with active flag, owner, session name, and runtime.

        Raises:
            RuntimeError: If the caller lacks task.control, or ``target`` is
                not a task the caller may control.

        Example:
            status = await client.cprofile_status()
            if status['active']:
                print(f"Profiling '{status['session']}' for {status['runtime']:.1f}s")
        """
        args: Dict[str, Any] = {}
        if target:
            args['target'] = target
        return await self.call('rrext_cprofile_status', **args)

    async def cprofile_report(self, target: Optional[str] = None) -> Dict[str, Any]:
        """
        Get the full cProfile report from the last completed session.

        Args:
            target: Task token if querying a pipeline, or None for server.

        Returns:
            Dict with 'report' key containing the full pstats text, or a
            placeholder message when no session has completed.

        Raises:
            RuntimeError: If the caller lacks task.control, or ``target`` is
                not a task the caller may control.

        Example:
            result = await client.cprofile_report()
            print(result['report'])
        """
        args: Dict[str, Any] = {}
        if target:
            args['target'] = target
        return await self.call('rrext_cprofile_report', **args)

    async def cprofile_report_tree(
        self,
        target: Optional[str] = None,
        max_depth: Optional[int] = None,
        min_pct: Optional[float] = None,
        include_system: Optional[bool] = None,
        thread: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Get a structured call tree from the last completed profiling session.

        Returns a hierarchical JSON tree suitable for flame graph, sunburst,
        and icicle visualisations.  Supports optional depth and minimum
        percentage pruning parameters.

        Args:
            target: Task token if querying a pipeline, or None for server.
            max_depth: Maximum tree depth before pruning (server default: 50).
            min_pct: Minimum cumtime percentage threshold for inclusion (server default: 0.1).
            include_system: Include stdlib/system functions in the tree (server default: True).
                When False, the server filters out system nodes and promotes
                project-code children.
            thread: Thread id from cprofile_threads() to get that thread's
                tree alone, or None (default) for all threads merged.

        Returns:
            Dict with 'tree' (root node), 'functions' (exact per-function
            totals; absent from older servers), 'total_time', and 'total_calls'.
            With no completed session, 'tree' is None and 'error' holds the
            message.

        Raises:
            RuntimeError: If the caller lacks task.control, or ``target`` is
                not a task the caller may control.

        Example:
            result = await client.cprofile_report_tree(max_depth=30, min_pct=0.5)
            tree = result['tree']
            print(f"Root has {len(tree['children'])} top-level functions")
        """
        # Send only what the caller set; the server owns the defaults
        optional = {'max_depth': max_depth, 'min_pct': min_pct, 'include_system': include_system}
        args: Dict[str, Any] = {key: value for key, value in optional.items() if value is not None}
        if target:
            args['target'] = target
        # 0 is a real thread id, so test for None rather than truthiness
        if thread is not None:
            args['thread'] = thread
        return await self.call('rrext_cprofile_report_tree', **args)

    async def cprofile_threads(self, target: Optional[str] = None) -> Dict[str, Any]:
        """
        List the threads profiled in the last completed session.

        Args:
            target: Task token if querying a pipeline, or None for server.

        Returns:
            Dict with 'threads', busiest first.  Each has 'id' (pass it to
            cprofile_report_tree() as thread), 'name', 'tid' (system thread id),
            'ttot', 'sched_count', 'functions' and 'calls'.  With no completed
            session, 'threads' is empty and 'error' holds the message.

        Raises:
            RuntimeError: If the caller lacks task.control, or ``target`` is
                not a task the caller may control.

        Example:
            result = await client.cprofile_threads()
            for thread in result['threads']:
                print(f"{thread['name']} (tid {thread['tid']}): {thread['ttot']:.3f}s")
        """
        args: Dict[str, Any] = {}
        if target:
            args['target'] = target
        return await self.call('rrext_cprofile_threads', **args)
