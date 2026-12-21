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
Tool pipeline fixture for integration tests.

Provides a minimal pipeline with a tool_python node whose ``execute`` tool
can be invoked via ``client.tool()`` without any external API keys or services.
"""

from typing import Any, Dict


def get_tool_pipeline(project_id: str = 'a1b2c3d4-tool-test-0000-000000000001') -> Dict[str, Any]:
    """
    Get a pipeline with a tool_python node for testing client.tool().

    The pipeline has a webhook source feeding into a tool_python node. The
    tool_python node exposes a ``python.execute`` tool that runs Python code
    in a sandbox -- no external dependencies required.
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
                'id': 'tool_python_1',
                'provider': 'rocketride.tool_python',
                'config': {},
                'input': [{'lane': 'text', 'from': 'webhook_1'}],
            },
            {
                'id': 'response_1',
                'provider': 'rocketride.response',
                'config': {'lanes': []},
                'input': [{'lane': 'text', 'from': 'webhook_1'}],
            },
        ],
        'source': 'webhook_1',
        'project_id': project_id,
    }
