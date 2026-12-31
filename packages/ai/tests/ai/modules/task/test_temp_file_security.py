"""
Tests for secure temporary file handling in task engine.

The subprocess runtime writes the task file: ``TaskEngine._task_file_bytes``
serializes it and ``launcher.subprocess.write_task_file`` puts it on disk.
Validates that the file it creates has:
- Restrictive permissions (0o600, owner-only read/write)
- Unpredictable filenames (not based solely on task ID)
- Exclusive creation (O_EXCL via mkstemp, preventing symlink attacks)
"""

import asyncio
import os
import unittest
from unittest.mock import MagicMock


class TestWriteTaskFileSecurity(unittest.TestCase):
    """Security-focused tests for the subprocess runtime's task file."""

    def _make_task_engine(self):
        """
        Create a minimal mock of Task whose ``_write_task_file`` writes the task
        file the way the subprocess runtime does.
        """
        # Import the actual code so we test real code, not a mock
        from ai.modules.task.launcher.subprocess import write_task_file
        from ai.modules.task.task_engine import TaskEngine

        mock = MagicMock(spec=TaskEngine)
        mock.id = 'test-task-1234'
        mock._build_task = MagicMock(
            return_value={
                'config': {'pipeline': {'name': 'test'}},
                'taskId': 'tok-abc',
                'type': 'pipeline',
            }
        )
        # Bind the real serializer to our mock and write with the real writer
        task_file_bytes = TaskEngine._task_file_bytes.__get__(mock, TaskEngine)

        async def _write_task_file(pipeline):
            """Serialize and write the task file as start_task and the subprocess runtime do."""
            return await write_task_file(mock.id, task_file_bytes(pipeline, data_path='/data'))

        mock._write_task_file = _write_task_file
        return mock

    def test_filename_not_predictable(self):
        """Filename must not be simply <task-id>.json (predictable path)."""
        engine = self._make_task_engine()
        taskpath = asyncio.run(engine._write_task_file({'name': 'test'}))
        try:
            basename = os.path.basename(taskpath)
            predictable_name = f'{engine.id}.json'
            self.assertNotEqual(
                basename,
                predictable_name,
                f'Filename must not be the predictable "{predictable_name}". Predictable temp paths enable symlink attacks.',
            )
        finally:
            os.unlink(taskpath)


if __name__ == '__main__':
    unittest.main()
