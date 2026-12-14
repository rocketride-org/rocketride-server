# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Find the task file a run was started with.

Kept in a module of its own, with standard-library imports only: a run reads
its task file before it installs its nodes' packages, and so before it may
import any third-party package (``ai.node``).
"""

from typing import Optional, Sequence


def task_file_path(argv: Sequence[str]) -> Optional[str]:
    """
    The task file this engine runs, found on the command line as the engine finds it.

    The engine strips its own options before the script sees ``sys.argv`` and
    runs every later argument that is not an option as a task file
    (``executeArguments``). The server's comes first (``task_argv`` puts it
    right after the script), ahead of anything a pipeline adds, so the first
    one is taken.

    Args:
        argv: The command line, the script first.

    Returns:
        The path, or None when there is none.
    """
    for arg in argv[1:]:
        if not arg.startswith('-'):
            return arg
    return None
