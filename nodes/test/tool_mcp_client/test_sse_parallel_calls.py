"""Tests for tool calls that run at the same time through one MCP SSE client.

Every answer comes on the client's one stream, into one queue: the wait of one
call can take the answer of another out of it, which must still reach its owner.
"""

import json
import os
import queue
import sys
import types

_NODE_SRC = os.path.join(os.path.dirname(__file__), '..', '..', 'src', 'nodes', 'tool_mcp_client')
sys.path.insert(0, _NODE_SRC)

import mcp_sse_client  # noqa: E402


class _TwoCallServer:
    """The client's HTTP client and the server behind it: once the second call is in, both are answered, the first one first."""

    def __init__(self):
        self.client = mcp_sse_client.McpSseClient(
            process=None, sse_endpoint='https://mcp.example.com/sse', http_client=self
        )
        self.client._handle_sse_event(event='endpoint', data='/messages?session=abc123')
        self.calls = []

    def post(self, url, *, content, headers, timeout):
        self.calls.append(json.loads(content))
        if len(self.calls) == 2:
            for call in self.calls:
                answer = {'jsonrpc': '2.0', 'id': call['id'], 'result': call['params']['arguments']}
                self.client._handle_sse_event(event='message', data=json.dumps(answer))
        return types.SimpleNamespace(status_code=202, content=b'')


def test_an_answer_another_call_took_out_of_the_queue_reaches_its_owner(monkeypatch):
    client = _TwoCallServer().client
    clock = types.SimpleNamespace(now=1000.0)
    monkeypatch.setattr(mcp_sse_client, 'time', types.SimpleNamespace(time=lambda: clock.now))
    second = []

    def take(timeout):
        # The clock moves with every look, so an answer that never comes ends its call and does not hang the test
        clock.now += timeout
        return queue.Queue.get(client._incoming, block=False)

    def first_wait(timeout):
        # While the first call waits, the second one runs from start to end: it takes both answers out of the
        # queue. The first call's wait then ends empty-handed, with its deadline passed
        client._incoming.get = take
        second.append(client.call_tool(name='echo', arguments={'n': 2}))
        clock.now += client._timeout_s + 1
        raise queue.Empty

    client._incoming.get = first_wait

    assert client.call_tool(name='echo', arguments={'n': 1}) == {'n': 1}
    assert second == [{'n': 2}]
