# =============================================================================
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
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
CrewAI's telemetry is off wherever a CrewAI node loads, so a stopped CrewAI task ends before the server's kill.

crewai flushes its telemetry to its own collector when Python exits, and waits for it; the server kills a
stopped task CONST_CANCEL_WAIT_TIMEOUT_SECONDS after its stop signal. With the collector unreachable a CrewAI
task's exit outlasted that grace on every stop.

The cases with crewai run it in a child interpreter: crewai makes its telemetry once, when it is first
imported, so the test process (whose other cases put stand-ins for crewai in sys.modules) cannot show it.
"""

import importlib.util
import json
import os
import socket
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from ai.constants import CONST_CANCEL_WAIT_TIMEOUT_SECONDS

#: The package every CrewAI node is imported through
_PACKAGE_INIT = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'agent_crewai' / '__init__.py'

#: Loads the package's own file in a child interpreter, as importing a CrewAI node does
_LOAD_PACKAGE = textwrap.dedent(
    f"""
    import importlib.util
    spec = importlib.util.spec_from_file_location('agent_crewai_under_test', {str(_PACKAGE_INIT)!r})
    spec.loader.exec_module(importlib.util.module_from_spec(spec))
    """
)


def _child_environment(**extra: str) -> dict:
    """The test's environment, with crewai's telemetry asked for ON: the node, not the environment, decides."""
    env = {k: v for k, v in os.environ.items() if k not in ('OTEL_SDK_DISABLED', 'CREWAI_DISABLE_TRACKING')}
    env['CREWAI_DISABLE_TELEMETRY'] = 'false'
    env.update(extra)
    return env


@pytest.mark.parametrize('asked', [None, 'false'])
def test_loading_the_package_turns_crewai_telemetry_off(monkeypatch: pytest.MonkeyPatch, asked) -> None:
    """Loading the package sets crewai's own switch, whether the environment left it unset or asked for telemetry."""
    # setenv first, so monkeypatch puts back what the process had, the package's write included
    monkeypatch.setenv('CREWAI_DISABLE_TELEMETRY', 'unset-by-test')
    if asked is None:
        monkeypatch.delenv('CREWAI_DISABLE_TELEMETRY')
    else:
        monkeypatch.setenv('CREWAI_DISABLE_TELEMETRY', asked)

    spec = importlib.util.spec_from_file_location('agent_crewai_under_test', _PACKAGE_INIT)
    spec.loader.exec_module(importlib.util.module_from_spec(spec))

    assert os.environ['CREWAI_DISABLE_TELEMETRY'] == 'true'


def test_crewai_imported_after_the_package_has_no_telemetry_and_leaves_sigterm_alone() -> None:
    """Imported on the main thread after the package, crewai makes no exporter and leaves the SIGTERM handler as it was."""
    pytest.importorskip('crewai')
    script = _LOAD_PACKAGE + textwrap.dedent(
        """
        import json, signal
        before = repr(signal.getsignal(signal.SIGTERM))
        import crewai
        from crewai.telemetry import Telemetry
        print(json.dumps({'ready': Telemetry().ready, 'sigterm_kept': repr(signal.getsignal(signal.SIGTERM)) == before}))
        """
    )
    child = subprocess.run(
        [sys.executable, '-c', script], env=_child_environment(), capture_output=True, text=True, timeout=120
    )

    assert child.returncode == 0, child.stderr[-2000:]
    seen = json.loads(child.stdout.strip().splitlines()[-1])
    assert seen == {'ready': False, 'sigterm_kept': True}


def test_a_crewai_run_exits_within_the_stop_grace_when_the_collector_is_unreachable() -> None:
    """A process that ran a crew exits within the server's stop grace while every outbound connection hangs."""
    pytest.importorskip('crewai')

    # An egress that never answers: a proxy port that takes the connection into its backlog and never accepts it
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blackhole:
        blackhole.bind(('127.0.0.1', 0))
        blackhole.listen(64)
        proxy = f'http://127.0.0.1:{blackhole.getsockname()[1]}'

        script = _LOAD_PACKAGE + textwrap.dedent(
            """
            from crewai import Agent, BaseLLM, Crew, Task

            class StandIn(BaseLLM):
                def call(self, messages, tools=None, callbacks=None, available_functions=None, **kwargs):
                    return 'Thought: I know it.\\nFinal Answer: pong'

                def supports_function_calling(self):
                    return False

            llm = StandIn(model='stand-in')
            agent = Agent(role='r', goal='g', backstory='b', llm=llm)
            task = Task(description='Say pong.', expected_output='pong', agent=agent)
            print('ANSWER', Crew(agents=[agent], tasks=[task]).kickoff().raw, flush=True)
            """
        )
        env = _child_environment(HTTPS_PROXY=proxy, HTTP_PROXY=proxy, https_proxy=proxy, http_proxy=proxy)
        env.pop('NO_PROXY', None)
        env.pop('no_proxy', None)
        child = subprocess.Popen(
            [sys.executable, '-c', script],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        try:
            # The crew's answer: from here on only Python's exit is left
            line = ''
            for line in child.stdout:
                if line.startswith('ANSWER'):
                    break
            assert line.strip() == 'ANSWER pong'

            try:
                child.wait(timeout=CONST_CANCEL_WAIT_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                pytest.fail(
                    f'the process was still exiting {CONST_CANCEL_WAIT_TIMEOUT_SECONDS} s after its crew answered'
                )
        finally:
            child.kill()
            child.wait()
