# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Each NER profile's title names the model it loads: "DeBERTa v3 (English)" used to load DistilBERT."""

import importlib.util
from pathlib import Path

_TEST = Path(__file__).parent
_spec = importlib.util.spec_from_file_location('_ner_discovery', _TEST / 'framework' / 'discovery.py')
_discovery = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_discovery)


def test_a_profile_title_names_the_model_it_loads():
    service = _discovery._parse_service_json(str(_TEST.parent / 'src' / 'nodes' / 'ner' / 'services.json'))
    for key, profile in service['properties'][0]['enum'].items():
        if key == 'custom':
            continue
        title, model = profile['title'], next(p['default'] for p in profile['properties'] if isinstance(p, dict))
        assert title.split()[0].lower().replace('-', '') in model.lower().replace('-', ''), (
            f'{key}: {title} loads {model}'
        )
        assert not ('(English)' in title and 'multilingual' in model.lower()), f'{key}: {title} loads {model}'
