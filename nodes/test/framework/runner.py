# =============================================================================
# MIT License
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

import json
import os
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .discovery import NodeTestConfig, TestCase, get_node_test_config
from .pipeline import PipelineBuilder
from .expectations import ExpectationValidator, ExpectationError

#: A field value naming an environment variable: ``${NAME}``, the whole value.
_ENV_VALUE = re.compile(r'^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$')


def _from_env(fields: Dict[str, Any]) -> Dict[str, Any]:
    """
    Read a connection's fields, a ``${NAME}`` value from the environment.

    A live test's key is the tester's own, so ``test.connection`` names its
    variable; the test group's ``requires`` skips the group when it is unset.

    Args:
        fields: The fields as ``test.connection`` writes them.

    Returns:
        The fields, each ``${NAME}`` replaced by the variable's value ('' when unset).
    """
    resolved = {}
    for name, value in fields.items():
        match = _ENV_VALUE.match(value) if isinstance(value, str) else None
        resolved[name] = os.environ.get(match.group(1), '') if match else value
    return resolved


def connection_group(config: NodeTestConfig) -> Optional[str]:
    """
    The xdist group of a node's tests: one per connection type, so no two of them run at once.

    The runner adds a connection of the type for the test's person, under a
    name of its run's own; the tests of one type still run one at a time, so
    the person never holds two of their connections at once.

    Args:
        config: The node's test configuration.

    Returns:
        ``connection-<type>`` for a node whose service declares a credential; None for one that declares none.
    """
    block = config.credentials
    return f'connection-{block["type"]}' if block and block.get('type') else None


class NodeTestRunner:
    """
    Executes node tests using rocketride

    Handles:
        - Pipeline setup and teardown
        - Test data loading (inline or from files)
        - Running test cases through the pipeline
        - Result validation
    """

    def __init__(
        self, client, config: NodeTestConfig, profile: Optional[str] = None, testdata_dir: Optional[str] = None
    ):
        """
        Initialize the test runner.

        Args:
            client: RocketRideClient instance (connected)
            config: Node test configuration
            profile: Optional profile to use
            testdata_dir: Directory for test data files (default: ./testdata)
        """
        self.client = client
        self.config = config
        self.profile = profile
        self.testdata_dir = Path(testdata_dir) if testdata_dir else self._default_testdata_dir()
        self.pipeline = None
        self.token = None
        self._is_started = False
        # The keyring connections this run added, deleted again at teardown
        self._connections: List[str] = []

    def _default_testdata_dir(self) -> Path:
        """Get default testdata directory (project root/testdata)."""
        # Go up from framework -> test -> nodes -> project root
        return Path(__file__).parent.parent.parent.parent / 'testdata'

    async def setup(self) -> Dict[str, Any]:
        """
        Set up the test pipeline.

        Returns:
            The pipeline configuration that was used
        """
        import json

        builder = PipelineBuilder(self.config, self.profile)
        self.pipeline = builder.build()
        # Client.use() expects the inner pipeline config (source, components at top level)
        pipeline_for_use = self.pipeline.get('pipeline', self.pipeline)

        # Debug: Show pipeline structure
        print(f'\n{"=" * 60}')
        print(f'[SETUP] Building pipeline for node: {self.config.node_name}')
        print(f'[SETUP] Profile: {self.profile or "default"}')
        print(f'[SETUP] Chain: {self.config.chain}')
        print(f'[SETUP] Controls: {self.config.controls}')
        print(f'[SETUP] Outputs: {self.config.outputs}')
        print(f'[SETUP] Pipeline:\n{json.dumps(self.pipeline, indent=2)}')
        print(f'{"=" * 60}\n')

        await self._connect_nodes(pipeline_for_use)
        result = await self.client.use(pipeline=pipeline_for_use)
        self.token = result.get('token')
        self._is_started = True

        print(f'[SETUP] Pipeline started, token: {self.token}')

        return self.pipeline

    async def _connect_nodes(self, pipeline: Dict[str, Any]) -> None:
        """
        Give each node that takes a connection one, named in its config.

        A node that takes a connection names it as the first key of its
        config (``connection``), and a run looks the name up for its person.
        Which nodes take one is the server's answer: a validation lists one
        entry per node whose ``credentials`` declaration applies to its
        config. For each type among them the test adds one connection of the
        person's own, under the type's standard name (``types``; its id for a
        type with none) and a suffix of this run's own
        (`` test <6 hex digits>``), its fields,
        secret fields and what it allows (``scopes``, a map by setting) from
        the ``test.connection`` of the first node of that type (a ``${NAME}``
        value read from the environment), and each such node names it. The
        pipeline's components are changed in place.

        Args:
            pipeline: The pipeline about to start (``components``).
        """
        # Step 1: the nodes that take a connection, by id
        checked = await self.client.validate(pipeline=pipeline)
        needs = {entry['node']: entry['type'] for entry in checked.get('credentials') or []}
        if not needs:
            return

        # Step 2: one connection of each type, under its standard name and this run's own suffix, so a connection
        # the test account already holds under the standard name is never met (a name is at most 64 characters)
        suffix = f' test {uuid.uuid4().hex[:6]}'
        wanted = set(needs.values())
        names: Dict[str, str] = {}
        for kind in await self.client.credentials.types():
            if kind['type'] in wanted:
                # A type whose label makes no valid name has no standard name: its id is one
                base = kind.get('standardName') or kind['type']
                names[kind['type']] = base[: 64 - len(suffix)].rstrip() + suffix
        added: Dict[str, str] = {}
        for component in pipeline.get('components', []):
            kind = needs.get(component.get('id'))
            if kind is None:
                continue
            if kind not in added:
                provider = component.get('provider')
                node = self.config if provider == self.config.provider else get_node_test_config(provider)
                connection = (node.connection if node else None) or {}
                # What the connection allows, as the test block's map names it (a model node's test allows every
                # model); a setting the map leaves out, every one when the block names none, allows everything
                allowed = {'scopes': connection['scopes']} if 'scopes' in connection else {}
                created = await self.client.credentials.create(
                    type=kind,
                    scope='user',
                    name=names[kind],
                    fields=_from_env(connection.get('fields') or {}),
                    secret_fields=_from_env(connection.get('secretFields') or {}),
                    **allowed,
                )
                self._connections.append(created['id'])
                added[kind] = created['name']
                print(f'[SETUP] Connection {created["name"]} ({kind}) added')

            # Step 3: the node names it, as the first key of its config
            component['config'] = {'connection': added[kind], **(component.get('config') or {})}
            print(f'[SETUP] {component["id"]} names connection {added[kind]}')

    async def teardown(self):
        """Tear down the test pipeline, and the connections it added."""
        if self._is_started and self.token:
            try:
                await self.client.terminate(self.token)
            except Exception:
                pass  # Ignore errors during teardown
            self._is_started = False
            self.token = None
        connections, self._connections = self._connections, []
        for connection_id in connections:
            try:
                await self.client.credentials.delete(connection_id)
            except Exception:
                pass  # Ignore errors during teardown

    def _load_input_data(self, input_data: Any, input_lane: str) -> bytes:
        """
        Load test input data as bytes.

        Input type is inferred from the lane:
            - text, questions, answers, etc. → inline content (string)
            - image, audio, video, documents → file path

        Examples:
            "text": "What is the capital?"     → inline text as bytes
            "image": "ocr/sample.png"          → load file bytes

        Args:
            input_data: The input value (string for text, file path for media)
            input_lane: The target input lane (determines interpretation)

        Returns:
            Data as bytes
        """
        # Lanes that expect file paths
        FILE_LANES = {'image', 'audio', 'video', 'documents'}

        # For file-based lanes, treat string as file path
        if input_lane in FILE_LANES and isinstance(input_data, str):
            file_path = self.testdata_dir / input_data
            with open(file_path, 'rb') as f:
                return f.read()

        # Explicit file reference: {"file": "path"} (works for any lane)
        if isinstance(input_data, dict) and 'file' in input_data:
            file_path = self.testdata_dir / input_data['file']
            with open(file_path, 'rb') as f:
                return f.read()

        # String input for text-based lanes
        if isinstance(input_data, str):
            return input_data.encode('utf-8')

        # Dict without file key - treat as JSON object (like Question)
        if isinstance(input_data, dict):
            return json.dumps(input_data).encode('utf-8')

        # List (array of objects)
        if isinstance(input_data, list):
            return json.dumps(input_data).encode('utf-8')

        # Fallback
        return str(input_data).encode('utf-8')

    async def run_case(self, case: TestCase) -> Tuple[Dict[str, Any], List[ExpectationError]]:
        """
        Run a single test case.

        Args:
            case: The test case to run

        Returns:
            Tuple of (results_dict, validation_errors)
        """
        if not self._is_started:
            raise RuntimeError('Pipeline not started. Call setup() first.')

        # Use case's lane when the node accepts it; else use pipeline's first lane (e.g. LLM with "text" case → "questions")
        if self.config.lanes and case.input_lane in self.config.lanes:
            pipeline_input_lane = case.input_lane
        elif self.config.lanes:
            pipeline_input_lane = next(iter(self.config.lanes.keys()))
        elif self.config.cases:
            pipeline_input_lane = self.config.cases[0].input_lane
        else:
            pipeline_input_lane = 'text'
        mime_type = f'lane/{pipeline_input_lane}'

        # Load input data (case.input_lane = type of input: text, image, etc.)
        data_bytes = self._load_input_data(case.input_data, case.input_lane)

        # For file-based lanes, use the real MIME type from the file extension
        # so that nodes receive e.g. "image/png" instead of "lane/image".
        FILE_LANES = {'image', 'audio', 'video', 'documents'}
        if pipeline_input_lane in FILE_LANES and isinstance(case.input_data, str):
            import mimetypes

            guessed, _ = mimetypes.guess_type(case.input_data)
            if guessed:
                mime_type = guessed

        # Node expects Question JSON on "questions" lane; wrap plain text when case gave a string
        if pipeline_input_lane == 'questions' and isinstance(case.input_data, str):
            data_bytes = json.dumps({'questions': [{'text': case.input_data}]}).encode('utf-8')

        # Debug: Show what we're sending
        print(f'\n{"=" * 60}')
        print(f'[TEST] Node: {self.config.node_name}, Profile: {self.profile or "default"}')
        print(f'[TEST] Input lane: {pipeline_input_lane}, MIME type: {mime_type}')
        print(f'[TEST] Input data: {case.input_data}')
        print(f'[TEST] Expected outputs: {self.config.outputs}')

        # Get a pipe and send data
        pipe = await self.client.pipe(self.token, objinfo={'name': f'test_{pipeline_input_lane}'}, mime_type=mime_type)

        try:
            await pipe.open()
            await pipe.write(data_bytes)
            result = await pipe.close()
        finally:
            # Ensure pipe is released
            pass

        # Debug: Show raw result (safely encode for Windows console)
        print(f'[TEST] Raw result keys: {result.keys() if isinstance(result, dict) else type(result)}')
        try:
            print(f'[TEST] Raw result: {result}')
        except UnicodeEncodeError:
            # Windows console can't display some Unicode chars (like █)
            print(f'[TEST] Raw result: {str(result).encode("ascii", "replace").decode("ascii")}')

        # Extract results per output lane
        results = self._extract_results(result)

        # Debug: Show extracted results (safely encode for Windows console)
        try:
            print(f'[TEST] Extracted results: {results}')
            print(f'[TEST] Expected: {case.expect}')
        except UnicodeEncodeError:
            print(f'[TEST] Extracted results: {str(results).encode("ascii", "replace").decode("ascii")}')
            print(f'[TEST] Expected: {str(case.expect).encode("ascii", "replace").decode("ascii")}')
        print(f'{"=" * 60}\n')

        # Validate expectations
        validator = ExpectationValidator(results)
        errors = validator.validate(case.expect)

        return results, errors

    def _extract_results(self, result: Dict[str, Any]) -> Dict[str, Any]:
        """
        Extract results organized by output lane.

        The response node captures results, and we need to organize
        them by which output lane they came from.
        """
        results = {}

        if isinstance(result, dict):
            for lane in self.config.outputs:
                if lane in result:
                    results[lane] = result[lane]
                elif f'{lane}_output' in result:
                    results[lane] = result[f'{lane}_output']

            if not results:
                if 'response' in result:
                    results['default'] = result['response']
                else:
                    results['default'] = result
        else:
            results['default'] = result

        return results

    async def run_all_cases(self) -> List[Tuple[TestCase, Dict[str, Any], List[ExpectationError]]]:
        """
        Run all test cases.

        Returns:
            List of (case, results, errors) tuples
        """
        results = []

        for case in self.config.cases:
            case_results, errors = await self.run_case(case)
            results.append((case, case_results, errors))

        return results


async def run_node_tests(
    client, config: NodeTestConfig, profile: Optional[str] = None
) -> List[Tuple[TestCase, Dict[str, Any], List[ExpectationError]]]:
    """
    Convenience function to run all tests for a node configuration.

    Args:
        client: Connected RocketRideClient
        config: Node test configuration
        profile: Optional profile to use

    Returns:
        List of (case, results, errors) tuples
    """
    runner = NodeTestRunner(client, config, profile)

    try:
        await runner.setup()
        return await runner.run_all_cases()
    finally:
        await runner.teardown()
