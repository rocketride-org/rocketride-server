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

# =============================================================================
# Automatically discovers and runs tests for nodes with 'test' configurations
# in their service*.json files.
# =============================================================================

import pytest
from typing import Tuple, Optional

from .framework import NodeTestConfig, NodeTestRunner


class TestDynamicNodes:
    """
    Dynamic tests for nodes with test configurations.

    Tests are automatically generated based on 'test' keys found in
    service*.json files. Each node can define:

    - requires: Environment variables needed (test skipped if missing)
    - profiles: Profiles to test (separate test run per profile)
    - controls: Control nodes to attach
    - chain: Pipeline chain (* = node under test)
    - outputs: Output lanes to capture
    - cases: Test cases with input/expect definitions

    Example service.json test config:

        "test": {
            "requires": ["ROCKETRIDE_OPENAI_KEY"],
            "profiles": ["openai-3_5-4K"],
            "controls": ["llm_openai"],
            "chain": ["preprocessor_langchain", "*"],
            "cases": [
                {
                    "text": "What is 2+2?",
                    "expect": {
                        "answers": { "contains": "4" }
                    }
                },
                {
                    "image": "ocr/sample.png",
                    "expect": {
                        "text": { "contains": "Hello" }
                    }
                }
            ]
        }
    """

    @pytest.mark.asyncio
    async def test_node_cases(self, client, node_test_config: Tuple[NodeTestConfig, Optional[str]]):
        """
        Run all test cases for a node configuration.

        This test is parametrized by pytest_generate_tests in conftest.py
        to run once per (node, profile) combination that has required env vars.
        """
        config, profile = node_test_config

        # Create and set up the test runner
        runner = NodeTestRunner(client, config, profile)

        try:
            # Set up the pipeline
            await runner.setup()

            # Run each test case
            for i, case in enumerate(config.cases):
                case_id = f'{config.node_name}:{profile or "default"}:case_{i}'

                try:
                    results, errors = await runner.run_case(case)

                    # Report any validation errors
                    if errors:
                        error_msgs = [f'  - {e.path}: {e.args[0]}' for e in errors]
                        pytest.fail(
                            f'Test case {case_id} failed validation:\n'
                            + '\n'.join(error_msgs)
                            + f'\n\nResults: {results}'
                        )

                except Exception as e:
                    pytest.fail(f'Test case {case_id} raised exception: {e}')

        finally:
            await runner.teardown()


class TestExpectationValidator:
    """The matchers test_node_cases relies on: each must pass a match and fail a miss, or node cases pass vacuously."""

    @pytest.mark.parametrize(
        'output, expectation, errors',
        [
            # text lane output is List[str]; equals/contains use the lane-aware shortcut
            ({'text': ['hello']}, {'text': {'equals': 'hello'}}, 0),
            ({'text': ['hello']}, {'text': {'equals': 'world'}}, 1),
            ({'text': ['hello world']}, {'text': {'contains': 'world'}}, 0),
            ({'text': ['hello world']}, {'text': {'contains': 'foo'}}, 1),
            ({'items': [1, 2, 3]}, {'items': {'notEmpty': True}}, 0),
            ({'items': []}, {'items': {'notEmpty': True}}, 1),
            ({'items': [1, 2, 3]}, {'items': {'minLength': 2}}, 0),
            ({'items': [1, 2, 3]}, {'items': {'minLength': 5}}, 1),
            ({'data': {'nested': {'value': 123}}}, {'data': {'hasProperty': 'nested'}}, 0),
            ({'data': {'nested': {'value': 123}}}, {'data': {'hasProperty': 'missing'}}, 1),
            (
                {'docs': [{'text': 'hello'}, {'text': 'world'}]},
                {'docs': {'any': {'property': {'path': 'text', 'equals': 'world'}}}},
                0,
            ),
            (
                {'docs': [{'text': 'hello'}, {'text': 'world'}]},
                {'docs': {'any': {'property': {'path': 'text', 'equals': 'nope'}}}},
                1,
            ),
        ],
    )
    def test_matcher(self, output, expectation, errors):
        """A matching expectation reports no error; a miss reports exactly one."""
        from .framework.expectations import ExpectationValidator

        assert len(ExpectationValidator(output).validate(expectation)) == errors
