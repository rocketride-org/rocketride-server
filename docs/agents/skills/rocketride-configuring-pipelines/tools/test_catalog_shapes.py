# MIT License -- see LICENSE in the repository root.
from contextlib import redirect_stderr
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('pipeline_validator', Path(__file__).with_name('validate-pipeline.py'))
validator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validator)


class CatalogShapeTests(unittest.TestCase):
    def test_bad_cache_falls_back_to_bundled_index(self):
        cases = [
            {},
            [5],
            [{'name': []}],
            [{'name': 'chat', 'lanes': ['questions']}],
            [{'name': 'chat', 'lanes': {'questions': 'answers'}}],
            [{'name': 'chat', 'classType': 5}],
            [{'name': 'chat'}, {'name': 'chat'}],
        ]
        for value in cases:
            with self.subTest(value=value), tempfile.TemporaryDirectory() as directory:
                cache = Path(directory) / '.rocketride'
                cache.mkdir()
                (cache / 'services-catalog.json').write_text(json.dumps(value))
                output = io.StringIO()
                with redirect_stderr(output):
                    catalog = validator.load_catalog(directory)
                self.assertIn('response_answers', catalog)
                self.assertIn('CACHE_CORRUPT', output.getvalue())

    def test_valid_cache_remains_preferred(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / '.rocketride'
            cache.mkdir()
            entry = {'name': 'local_node', 'classType': ['source'], 'lanes': {'_source': ['text']}}
            (cache / 'services-catalog.json').write_text(json.dumps([entry]))
            self.assertEqual(validator.load_catalog(directory), {'local_node': entry})

    def test_malformed_bundle_disables_lane_checks_with_diagnostic(self):
        with tempfile.TemporaryDirectory() as directory:
            output = io.StringIO()
            with (
                patch.object(validator.os.path, 'isfile', return_value=True),
                patch.object(validator, 'read_catalog', side_effect=ValueError('invalid lanes')),
                redirect_stderr(output),
            ):
                self.assertIsNone(validator.load_catalog(directory))
            self.assertIn('lane checks will be skipped', output.getvalue())

    def test_entire_bundled_index_passes_shape_checks(self):
        bundle = Path(__file__).parents[2] / 'rocketride-designing-pipelines' / 'LAYER1_NODE_INDEX.json'
        self.assertGreater(len(validator.read_catalog(bundle)), 100)


if __name__ == '__main__':
    unittest.main()
