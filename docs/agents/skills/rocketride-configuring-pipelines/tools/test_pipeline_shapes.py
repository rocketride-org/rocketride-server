# MIT License -- see LICENSE in the repository root.
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location('pipeline_validator', Path(__file__).with_name('validate-pipeline.py'))
validator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validator)


class PipelineShapeTests(unittest.TestCase):
    def validate(self, obj):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'test.pipe'
            path.write_text(json.dumps(obj))
            return validator.static_validate(str(path))

    def test_malformed_shapes_return_errors(self):
        cases = [
            [],
            None,
            5,
            {'components': {}},
            {'components': [5]},
            {'components': [{'id': [], 'provider': 'chat'}]},
            {'components': [{'id': 'a', 'provider': {}}]},
            {'source': [], 'components': []},
        ]
        for obj in cases:
            with self.subTest(obj=obj):
                errors, _ = self.validate(obj)
                self.assertTrue(errors)

    def test_nested_fields_are_checked_before_graph_walk(self):
        for field, value in [
            ('config', 'x'),
            ('input', {}),
            ('control', 'x'),
            ('input', [5]),
            ('control', [None]),
            ('input', [{'from': [], 'lane': 'questions'}]),
            ('input', [{'from': 'a', 'lane': []}]),
        ]:
            with self.subTest(field=field, value=value):
                errors, _ = self.validate({'components': [{'id': 'a', 'provider': 'chat', field: value}]})
                self.assertTrue(any(field in error for error in errors))

    def test_valid_pipeline_still_checks_graph_errors(self):
        errors, _ = self.validate(
            {
                'components': [
                    {'id': 'chat', 'provider': 'chat', 'config': {'mode': 'Source'}},
                    {'id': 'answer', 'provider': 'response_answers', 'input': [{'from': 'missing', 'lane': 'answers'}]},
                ]
            }
        )
        self.assertTrue(any('not a component id' in error for error in errors))

    def test_cli_reports_errors_without_a_traceback(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'bad.pipe'
            path.write_text('{"components": [5]}')
            result = subprocess.run(
                [sys.executable, str(Path(__file__).with_name('validate-pipeline.py')), '--static', str(path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn('components[0] must be an object', result.stdout)
            self.assertNotIn('Traceback', result.stderr)

    def test_shipped_examples_keep_their_existing_results(self):
        root = Path(__file__).resolve().parents[5]
        for path in (root / 'examples').glob('*.pipe'):
            with self.subTest(path=path.name):
                errors = validator.structural_errors(json.loads(path.read_text()))
                self.assertEqual(errors, [])


if __name__ == '__main__':
    unittest.main()
