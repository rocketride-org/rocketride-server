# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Network-free unit tests for the authoritative_overlay node.

Covers number normalization, period-scoped SEC matching, CIK handling, and the
writeAnswers emit contract (match returns normally; abstain calls preventDefault).
"""

from __future__ import annotations

import json
import importlib
import sys
import types
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src' / 'nodes'))

_STUB_MODULE_NAMES = (
    'rocketlib',
    'ai',
    'ai.common',
    'ai.common.schema',
)


def _install_stubs() -> None:
    rocketlib = types.ModuleType('rocketlib')
    rocketlib.IInstanceBase = object
    rocketlib.IGlobalBase = object
    rocketlib.debug = lambda *_a, **_k: None
    rocketlib.warning = lambda *_a, **_k: None
    sys.modules['rocketlib'] = rocketlib

    sys.modules['ai'] = types.ModuleType('ai')
    sys.modules['ai.common'] = types.ModuleType('ai.common')

    schema = types.ModuleType('ai.common.schema')
    schema.Answer = type('Answer', (), {})
    sys.modules['ai.common.schema'] = schema


@contextmanager
def _scoped_stubs() -> Iterator[None]:
    original = {name: sys.modules.get(name) for name in _STUB_MODULE_NAMES}
    _install_stubs()
    try:
        yield
    finally:
        for name, module in original.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


with _scoped_stubs():
    _iglobal_module = importlib.import_module('authoritative_overlay.IGlobal')
    _iinstance_module = importlib.import_module('authoritative_overlay.IInstance')
    _sec_module = importlib.import_module('authoritative_overlay.connectors.sec')
    from authoritative_overlay.IInstance import IInstance, _normalize_number
    from authoritative_overlay.connectors.sec import PERIOD_SCOPE_KEYS, query_sec, select_official_values

#: The HTTP session the connector tests hand to query_sec; its requests are patched per test.
_SESSION = requests.Session()


def _redirect_helper():
    """Load ``nodes/test/_redirect.py`` by path, since this folder is not a package.

    Not by putting ``nodes/test`` on ``sys.path``: its node-named subdirectories would shadow the
    real node packages under ``src/nodes`` for any later fresh import, which is what the comment in
    ``nodes/test/conftest.py`` forbids. Loading the one file by location reaches it without
    offering the directory to anything else.

    It is loaded as a member of a private package whose path is ``nodes/test``, not as a lone
    file: ``_redirect.py`` imports its sibling ``_real_utils`` relatively, which a file with no
    package cannot do ("attempted relative import with no known parent package").
    """
    package = sys.modules.get('_overlay_test_helpers')
    if package is None:
        package = types.ModuleType('_overlay_test_helpers')
        package.__path__ = [str(Path(__file__).resolve().parents[1])]
        sys.modules['_overlay_test_helpers'] = package
    return importlib.import_module('_overlay_test_helpers._redirect')


def test_services_description_lists_every_supported_period_selector():
    """Keep the operator-facing selector list aligned with connector behavior."""
    service_path = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'authoritative_overlay' / 'services.json'
    description = ' '.join(json.loads(service_path.read_text())['description'])
    assert f'({" / ".join(PERIOD_SCOPE_KEYS)})' in description


# --- _normalize_number -------------------------------------------------------


@pytest.mark.parametrize(
    ('raw', 'expected'),
    [
        ('$1,234.56', 1234.56),
        ('€1,000', 1000.0),
        ('(1.5m)', -1_500_000.0),
        ('(1.5)', -1.5),
        ('2.5k', 2500.0),
        ('3b', 3_000_000_000.0),
        ('1.5 in thousands', 1500.0),
        ('2 in millions', 2_000_000.0),
        ('1 in billions', 1_000_000_000.0),
        ('  42  ', 42.0),
    ],
)
def test_normalize_number_branches(raw, expected):
    assert _normalize_number(raw) == expected


def test_normalize_number_junk_returns_none():
    assert _normalize_number('not-a-number') is None
    assert _normalize_number('n/a') is None


# --- select_official_values (period scope) -----------------------------------


_UNITS = {
    'USD': [
        {
            'end': '2010-09-25',
            'val': 5520000000,
            'accn': 'annual-2010',
            'fy': 2010,
            'fp': 'FY',
            'form': '10-K',
        },
        {
            'end': '2024-09-28',
            'val': 68960000000,
            'accn': 'annual-2024',
            'fy': 2024,
            'fp': 'FY',
            'form': '10-K',
        },
        {
            'end': '2025-09-27',
            'val': 69860000000,
            'accn': 'annual-2025',
            'fy': 2025,
            'fp': 'FY',
            'form': '10-K',
        },
        {
            'end': '2025-03-29',
            'val': 74362000000,
            'accn': 'quarter-2025-q2',
            'fy': 2025,
            'fp': 'Q2',
            'form': '10-Q',
        },
    ]
}
_REPORT_DATES = {
    'annual-2010': '2010-09-25',
    'annual-2024': '2024-09-28',
    'annual-2025': '2025-09-27',
    'quarter-2025-q2': '2025-03-29',
}


def test_select_requires_a_period_filter():
    # Unscoped lookup would accept any historical value; fail closed instead.
    assert select_official_values(_UNITS, None) == []
    assert select_official_values(_UNITS, {}) == []
    assert select_official_values(_UNITS, {'unit': 'USD'}) == []


def test_select_scopes_to_form_and_fy():
    assert select_official_values(_UNITS, {'form': '10-K', 'fy': 2025}) == []
    values = select_official_values(_UNITS, {'form': '10-K', 'fy': 2025}, _REPORT_DATES)
    assert values == [69860000000.0]


def test_select_does_not_match_other_years():
    values = select_official_values(_UNITS, {'form': '10-K', 'fy': 2025}, _REPORT_DATES)
    assert 5520000000.0 not in values
    assert 68960000000.0 not in values
    assert 74362000000.0 not in values


def test_select_form_disambiguates_10q_from_10k():
    values = select_official_values(_UNITS, {'form': '10-Q', 'fy': 2025}, _REPORT_DATES)
    assert values == [74362000000.0]


def test_select_end_date():
    values = select_official_values(_UNITS, {'end': '2024-09-28'})
    assert values == [68960000000.0]


def test_select_unit_filter():
    mixed = {
        'USD': [{'end': '2025-12-31', 'val': 10, 'form': '10-K', 'fy': 2025}],
        'shares': [{'end': '2025-12-31', 'val': 99, 'form': '10-K', 'fy': 2025}],
    }
    assert select_official_values(mixed, {'end': '2025-12-31', 'unit': 'USD'}) == [10.0]


@pytest.mark.parametrize(
    ('measurements', 'filters'),
    [
        (
            [
                {'end': '2025-12-31', 'val': 100, 'accn': 'original'},
                {'end': '2025-12-31', 'val': 120, 'accn': 'restated'},
            ],
            {'end': '2025-12-31'},
        ),
        (
            [
                {
                    'start': '2025-01-01',
                    'end': '2025-03-31',
                    'frame': 'CY2025Q1',
                    'val': 100,
                    'accn': 'original',
                },
                {
                    'start': '2025-01-01',
                    'end': '2025-03-31',
                    'frame': 'CY2025Q1',
                    'val': 120,
                    'accn': 'restated',
                },
            ],
            {'frame': 'CY2025Q1'},
        ),
    ],
)
def test_select_abstains_from_conflicting_values_for_same_period(measurements, filters):
    """Never choose between conflicting original and restated filing values."""
    assert select_official_values({'USD': measurements}, filters) == []


def test_select_implicit_period_abstains_from_conflicting_values():
    measurements = [
        {
            'start': '2025-01-01',
            'end': '2025-12-31',
            'val': 100,
            'accn': 'original',
            'fy': 2025,
            'fp': 'FY',
            'form': '10-K',
        },
        {
            'start': '2025-01-01',
            'end': '2025-12-31',
            'val': 120,
            'accn': 'restated',
            'fy': 2025,
            'fp': 'FY',
            'form': '10-K',
        },
    ]
    report_dates = {'original': '2025-12-31', 'restated': '2025-12-31'}

    assert (
        select_official_values(
            {'USD': measurements},
            {'form': '10-K', 'fy': 2025, 'fp': 'FY'},
            report_dates,
        )
        == []
    )


def test_select_allows_equal_duplicate_values_for_same_period():
    measurements = [
        {'end': '2025-12-31', 'val': 100, 'accn': 'first'},
        {'end': '2025-12-31', 'val': 100.0, 'accn': 'second'},
    ]

    assert select_official_values({'USD': measurements}, {'end': '2025-12-31'}) == [100.0, 100.0]


@pytest.mark.parametrize('invalid_value', [None, 'not-a-number'])
def test_select_abstains_when_any_matching_value_is_invalid(invalid_value):
    measurements = [
        {'end': '2025-12-31', 'val': 100, 'accn': 'valid'},
        {'end': '2025-12-31', 'val': invalid_value, 'accn': 'invalid'},
    ]

    assert select_official_values({'USD': measurements}, {'end': '2025-12-31'}) == []


def test_select_explicit_filter_can_exclude_conflicting_filing():
    measurements = [
        {'end': '2025-12-31', 'val': 100, 'accn': 'annual', 'form': '10-K'},
        {'end': '2025-12-31', 'val': 120, 'accn': 'quarterly', 'form': '10-Q'},
    ]

    assert select_official_values(
        {'USD': measurements},
        {'end': '2025-12-31', 'form': '10-K'},
    ) == [100.0]


# --- query_sec ---------------------------------------------------------------


def test_query_sec_blank_cik_does_not_hit_network():
    with patch.object(requests.Session, 'get') as get:
        assert query_sec('Revenues', '', {'form': '10-K', 'fy': 2025}, session=_SESSION) is None
        get.assert_not_called()


def test_query_sec_unit_without_period_does_not_hit_network():
    with patch.object(requests.Session, 'get') as get:
        assert query_sec('Revenues', '0000320193', {'unit': 'USD'}, session=_SESSION) == []
        get.assert_not_called()


def test_query_sec_applies_filters_to_response():
    body = {'units': _UNITS}
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = body
    response.raise_for_status.return_value = None
    with patch.object(requests.Session, 'get', return_value=response) as get:
        values = query_sec(
            'AccountsPayableCurrent',
            '0000320193',
            {'form': '10-K', 'fy': 2025, 'end': '2025-09-27'},
            session=_SESSION,
        )
    assert values == [69860000000.0]
    assert 'User-Agent' in get.call_args.kwargs['headers']
    assert 'support@rocketride.org' in get.call_args.kwargs['headers']['User-Agent']


# The concept is one segment of the SEC URL's path, and it comes from the answer.

_CONCEPT_BASE_URL = 'https://data.sec.gov/api/xbrl/companyconcept/CIK0000320193/us-gaap/'
_SCOPED = {'form': '10-K', 'fy': 2025, 'end': '2025-09-27'}


def _concept_answer():
    """An SEC company-concept response that matches ``_SCOPED``."""
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {'units': _UNITS}
    response.raise_for_status.return_value = None
    return response


@contextmanager
def _sec_log() -> Iterator[list]:
    """The connector's warning and debug lines, recorded."""
    lines = []
    with (
        patch.object(_sec_module, 'warning', side_effect=lambda message: lines.append(message)),
        patch.object(_sec_module, 'debug', side_effect=lambda message: lines.append(message)),
    ):
        yield lines


@pytest.mark.parametrize(
    'concept',
    [
        '../../submissions/CIK0000320193',
        'Revenues?QX7=1',
        'Revenues/../QX7',
        'Revenues#QX7',
        'Revenues\nQX7',
    ],
)
def test_query_sec_refuses_a_concept_that_is_not_one_path_segment(concept):
    with _sec_log() as lines, patch.object(requests.Session, 'get', return_value=_concept_answer()) as get:
        assert query_sec(concept, '0000320193', _SCOPED, session=_SESSION) is None

    # No request at all: the concept reaches no other path and no query string
    get.assert_not_called()
    logged = ' '.join(lines)
    assert f'a concept of {len(concept)} characters that is not a us-gaap concept name' in logged
    assert 'QX7' not in logged and 'submissions' not in logged


def test_query_sec_requests_a_us_gaap_name_as_its_own_segment():
    with patch.object(requests.Session, 'get', return_value=_concept_answer()) as get:
        assert query_sec('AccountsPayableCurrent', '0000320193', _SCOPED, session=_SESSION) == [69860000000.0]

    assert get.call_args.args[0] == f'{_CONCEPT_BASE_URL}AccountsPayableCurrent.json'


def test_a_failed_sec_request_is_logged_without_its_url():
    failure = requests.ConnectionError(f'Max retries exceeded with url: {_CONCEPT_BASE_URL}Revenues.json')
    with _sec_log() as lines, patch.object(requests.Session, 'get', side_effect=failure):
        assert query_sec('Revenues', '0000320193', _SCOPED, session=_SESSION) is None

    assert lines == ['US SEC API query for concept Revenues failed (ConnectionError)']


def test_query_sec_uses_filing_report_date_to_exclude_comparative_fact():
    concept_response = MagicMock()
    concept_response.status_code = 200
    concept_response.raise_for_status.return_value = None
    concept_response.json.return_value = {
        'units': {
            'USD': [
                {
                    'end': '2024-09-28',
                    'val': 68960000000,
                    'accn': '0000320193-25-000079',
                    'fy': 2025,
                    'fp': 'FY',
                    'form': '10-K',
                    'filed': '2025-10-31',
                    'frame': 'CY2024Q3I',
                },
                {
                    'end': '2025-09-27',
                    'val': 69860000000,
                    'accn': '0000320193-25-000079',
                    'fy': 2025,
                    'fp': 'FY',
                    'form': '10-K',
                    'filed': '2025-10-31',
                },
            ]
        }
    }
    submissions_response = MagicMock()
    submissions_response.status_code = 200
    submissions_response.raise_for_status.return_value = None
    submissions_response.json.return_value = {
        'filings': {
            'recent': {
                'accessionNumber': ['0000320193-25-000079'],
                'reportDate': ['2025-09-27'],
            },
            'files': [],
        }
    }

    with patch.object(
        requests.Session,
        'get',
        side_effect=[concept_response, submissions_response],
    ) as get:
        values = query_sec(
            'AccountsPayableCurrent',
            '0000320193',
            {'form': '10-K', 'fy': 2025, 'unit': 'USD'},
            session=_SESSION,
        )

    assert values == [69860000000.0]
    assert get.call_count == 2
    assert '/submissions/CIK0000320193.json' in get.call_args_list[1].args[0]


def test_query_sec_scopes_duration_facts_to_filing_report_date():
    concept_response = MagicMock()
    concept_response.status_code = 200
    concept_response.raise_for_status.return_value = None
    concept_response.json.return_value = {
        'units': {
            'USD': [
                {
                    'start': '2022-09-25',
                    'end': '2023-09-30',
                    'val': 383285000000,
                    'accn': '0000320193-25-000079',
                    'fy': 2025,
                    'fp': 'FY',
                    'form': '10-K',
                },
                {
                    'start': '2023-10-01',
                    'end': '2024-09-28',
                    'val': 391035000000,
                    'accn': '0000320193-25-000079',
                    'fy': 2025,
                    'fp': 'FY',
                    'form': '10-K',
                },
                {
                    'start': '2024-09-29',
                    'end': '2025-09-27',
                    'val': 416161000000,
                    'accn': '0000320193-25-000079',
                    'fy': 2025,
                    'fp': 'FY',
                    'form': '10-K',
                },
            ]
        }
    }
    submissions_response = MagicMock()
    submissions_response.status_code = 200
    submissions_response.raise_for_status.return_value = None
    submissions_response.json.return_value = {
        'filings': {
            'recent': {
                'accessionNumber': ['0000320193-25-000079'],
                'reportDate': ['2025-09-27'],
            },
            'files': [],
        }
    }

    with patch.object(
        requests.Session,
        'get',
        side_effect=[concept_response, submissions_response],
    ):
        values = query_sec(
            'RevenueFromContractWithCustomerExcludingAssessedTax',
            '0000320194',
            {'form': '10-K', 'fy': 2025, 'fp': 'FY', 'unit': 'USD'},
            session=_SESSION,
        )

    assert values == [416161000000.0]


def test_select_abstains_when_same_report_date_has_multiple_durations():
    units = {
        'USD': [
            {
                'start': '2024-09-29',
                'end': '2025-03-29',
                'val': 219659000000,
                'accn': 'quarterly-filing',
                'fy': 2025,
                'fp': 'Q2',
                'form': '10-Q',
            },
            {
                'start': '2024-12-29',
                'end': '2025-03-29',
                'val': 95359000000,
                'accn': 'quarterly-filing',
                'fy': 2025,
                'fp': 'Q2',
                'form': '10-Q',
            },
        ]
    }
    filters = {'form': '10-Q', 'fy': 2025, 'fp': 'Q2', 'unit': 'USD'}

    assert select_official_values(units, filters, {'quarterly-filing': '2025-03-29'}) == []


def test_select_start_date_disambiguates_duration():
    units = {
        'USD': [
            {
                'start': '2024-09-29',
                'end': '2025-03-29',
                'val': 219659000000,
                'accn': 'quarterly-filing-explicit',
                'fy': 2025,
                'fp': 'Q2',
                'form': '10-Q',
            },
            {
                'start': '2024-12-29',
                'end': '2025-03-29',
                'val': 95359000000,
                'accn': 'quarterly-filing-explicit',
                'fy': 2025,
                'fp': 'Q2',
                'form': '10-Q',
            },
        ]
    }
    filters = {
        'form': '10-Q',
        'fy': 2025,
        'fp': 'Q2',
        'start': '2024-12-29',
        'unit': 'USD',
    }

    assert select_official_values(
        units,
        filters,
        {'quarterly-filing-explicit': '2025-03-29'},
    ) == [95359000000.0]


def test_query_sec_abstains_when_filters_span_multiple_report_dates():
    concept_response = MagicMock()
    concept_response.status_code = 200
    concept_response.raise_for_status.return_value = None
    concept_response.json.return_value = {
        'units': {
            'USD': [
                {'end': '2024-12-31', 'val': 1, 'accn': 'first', 'fy': 2025, 'form': '10-K'},
                {'end': '2025-12-31', 'val': 2, 'accn': 'second', 'fy': 2025, 'form': '10-K'},
            ]
        }
    }
    submissions_response = MagicMock()
    submissions_response.status_code = 200
    submissions_response.raise_for_status.return_value = None
    submissions_response.json.return_value = {
        'filings': {
            'recent': {
                'accessionNumber': ['first', 'second'],
                'reportDate': ['2024-12-31', '2025-12-31'],
            },
            'files': [],
        }
    }

    with patch.object(
        requests.Session,
        'get',
        side_effect=[concept_response, submissions_response],
    ):
        values = query_sec('Revenue', '0000320195', {'form': '10-K', 'fy': 2025, 'unit': 'USD'}, session=_SESSION)

    assert values == []


def test_query_sec_fails_closed_when_matching_fact_has_no_accession():
    response = MagicMock()
    response.status_code = 200
    response.raise_for_status.return_value = None
    response.json.return_value = {'units': {'USD': [{'end': '2025-12-31', 'val': 2, 'fy': 2025, 'form': '10-K'}]}}
    with patch.object(requests.Session, 'get', return_value=response) as get:
        values = query_sec('Revenue', '0000320196', {'form': '10-K', 'fy': 2025, 'unit': 'USD'}, session=_SESSION)
    assert values == []
    assert get.call_count == 1


def test_query_sec_no_matching_fact_does_not_fetch_submission_index():
    response = MagicMock()
    response.status_code = 200
    response.raise_for_status.return_value = None
    response.json.return_value = {
        'units': {'USD': [{'end': '2024-12-31', 'val': 1, 'accn': 'older', 'fy': 2024, 'form': '10-K'}]}
    }
    with patch.object(requests.Session, 'get', return_value=response) as get:
        values = query_sec('Revenue', '0000320196', {'form': '10-K', 'fy': 2025, 'unit': 'USD'}, session=_SESSION)
    assert values == []
    assert get.call_count == 1


def test_query_sec_submission_failure_returns_none():
    concept_response = MagicMock()
    concept_response.status_code = 200
    concept_response.raise_for_status.return_value = None
    concept_response.json.return_value = {
        'units': {'USD': [{'end': '2025-12-31', 'val': 2, 'accn': 'first', 'fy': 2025, 'form': '10-K'}]}
    }
    with patch.object(
        requests.Session,
        'get',
        side_effect=[concept_response, requests.exceptions.Timeout('timed out')],
    ):
        values = query_sec('Revenue', '0000320197', {'form': '10-K', 'fy': 2025, 'unit': 'USD'}, session=_SESSION)
    assert values is None


def test_query_sec_resolves_report_date_from_historical_submission_file():
    concept_response = MagicMock()
    concept_response.status_code = 200
    concept_response.raise_for_status.return_value = None
    concept_response.json.return_value = {
        'units': {
            'USD': [
                {
                    'end': '2010-09-25',
                    'val': 5520000000,
                    'accn': 'historical-accession',
                    'fy': 2010,
                    'form': '10-K',
                }
            ]
        }
    }
    index_response = MagicMock()
    index_response.status_code = 200
    index_response.raise_for_status.return_value = None
    index_response.json.return_value = {
        'filings': {
            'recent': {'accessionNumber': [], 'reportDate': []},
            'files': [{'name': 'CIK0000320198-submissions-001.json'}],
        }
    }
    historical_response = MagicMock()
    historical_response.status_code = 200
    historical_response.raise_for_status.return_value = None
    historical_response.json.return_value = {
        'accessionNumber': ['historical-accession'],
        'reportDate': ['2010-09-25'],
    }

    with patch.object(
        requests.Session,
        'get',
        side_effect=[concept_response, index_response, historical_response],
    ) as get:
        values = query_sec(
            'AccountsPayableCurrent',
            '0000320198',
            {'form': '10-K', 'fy': 2010, 'unit': 'USD'},
            session=_SESSION,
        )

    assert values == [5520000000.0]
    assert get.call_count == 3
    assert get.call_args_list[2].args[0].endswith('/CIK0000320198-submissions-001.json')


def test_query_sec_missing_accession_does_not_scan_unrelated_historical_files():
    """Fail closed without downloading shards whose filing range cannot match."""
    concept_response = MagicMock()
    concept_response.status_code = 200
    concept_response.raise_for_status.return_value = None
    concept_response.json.return_value = {
        'units': {
            'USD': [
                {
                    'end': '2025-12-31',
                    'val': 2,
                    'accn': '0000320201-25-000999',
                    'fy': 2025,
                    'form': '10-K',
                }
            ]
        }
    }
    index_response = MagicMock()
    index_response.status_code = 200
    index_response.raise_for_status.return_value = None
    index_response.json.return_value = {
        'filings': {
            'recent': {'accessionNumber': [], 'reportDate': []},
            'files': [
                {
                    'name': 'CIK0000320201-submissions-001.json',
                    'filingFrom': '1994-01-01',
                    'filingTo': '2015-12-31',
                }
            ],
        }
    }

    with patch.object(
        requests.Session,
        'get',
        side_effect=[concept_response, index_response],
    ) as get:
        values = query_sec('Revenue', '0000320201', {'form': '10-K', 'fy': 2025, 'unit': 'USD'}, session=_SESSION)

    assert values == []
    assert get.call_count == 2


def test_query_sec_reuses_submission_metadata_within_one_task():
    """Repeated answers in one task share the SEC submission index."""

    def response(payload):
        result = MagicMock()
        result.status_code = 200
        result.raise_for_status.return_value = None
        result.json.return_value = payload
        return result

    concept = {
        'units': {
            'USD': [
                {
                    'end': '2025-12-31',
                    'val': 2,
                    'accn': '0000320202-25-000001',
                    'fy': 2025,
                    'form': '10-K',
                }
            ]
        }
    }
    index = {
        'filings': {
            'recent': {
                'accessionNumber': ['0000320202-25-000001'],
                'reportDate': ['2025-12-31'],
            },
            'files': [],
        }
    }
    cache = {}
    with patch.object(
        requests.Session,
        'get',
        side_effect=[response(concept), response(index), response(concept)],
    ) as get:
        first = query_sec('Revenue', '0000320202', {'form': '10-K', 'fy': 2025}, cache, session=_SESSION)
        second = query_sec('Revenue', '0000320202', {'form': '10-K', 'fy': 2025}, cache, session=_SESSION)

    assert first == second == [2.0]
    assert get.call_count == 3


def test_query_sec_refreshes_submission_index_for_new_filing():
    def response(payload):
        result = MagicMock()
        result.status_code = 200
        result.raise_for_status.return_value = None
        result.json.return_value = payload
        return result

    old_concept = {
        'units': {
            'USD': [
                {
                    'end': '2024-12-31',
                    'val': 1,
                    'accn': 'old-accession',
                    'fy': 2024,
                    'form': '10-K',
                }
            ]
        }
    }
    old_index = {
        'filings': {
            'recent': {
                'accessionNumber': ['old-accession'],
                'reportDate': ['2024-12-31'],
            },
            'files': [],
        }
    }
    new_concept = {
        'units': {
            'USD': [
                {
                    'end': '2025-12-31',
                    'val': 2,
                    'accn': 'new-accession',
                    'fy': 2025,
                    'form': '10-K',
                }
            ]
        }
    }
    new_index = {
        'filings': {
            'recent': {
                'accessionNumber': ['new-accession', 'old-accession'],
                'reportDate': ['2025-12-31', '2024-12-31'],
            },
            'files': [],
        }
    }

    with patch.object(
        requests.Session,
        'get',
        side_effect=[
            response(old_concept),
            response(old_index),
            response(new_concept),
            response(new_index),
        ],
    ) as get:
        old_values = query_sec('Revenue', '0000320199', {'form': '10-K', 'fy': 2024}, session=_SESSION)
        new_values = query_sec('Revenue', '0000320199', {'form': '10-K', 'fy': 2025}, session=_SESSION)

    assert old_values == [1.0]
    assert new_values == [2.0]
    assert get.call_count == 4


def test_query_sec_refreshes_same_historical_shard_for_rolled_filing():
    def response(payload):
        result = MagicMock()
        result.status_code = 200
        result.raise_for_status.return_value = None
        result.json.return_value = payload
        return result

    shard_name = 'CIK0000320200-submissions-001.json'

    def concept(accession, year, value):
        return {
            'units': {
                'USD': [
                    {
                        'end': f'{year}-12-31',
                        'val': value,
                        'accn': accession,
                        'fy': year,
                        'form': '10-K',
                    }
                ]
            }
        }

    index = {
        'filings': {
            'recent': {'accessionNumber': [], 'reportDate': []},
            'files': [{'name': shard_name}],
        }
    }
    old_shard = {'accessionNumber': ['archived-a'], 'reportDate': ['2024-12-31']}
    updated_shard = {
        'accessionNumber': ['rolled-b', 'archived-a'],
        'reportDate': ['2025-12-31', '2024-12-31'],
    }

    with patch.object(
        requests.Session,
        'get',
        side_effect=[
            response(concept('archived-a', 2024, 1)),
            response(index),
            response(old_shard),
            response(concept('rolled-b', 2025, 2)),
            response(index),
            response(updated_shard),
        ],
    ) as get:
        old_values = query_sec('Revenue', '0000320200', {'form': '10-K', 'fy': 2024}, session=_SESSION)
        new_values = query_sec('Revenue', '0000320200', {'form': '10-K', 'fy': 2025}, session=_SESSION)

    assert old_values == [1.0]
    assert new_values == [2.0]
    assert get.call_count == 6


# --- IInstance.writeAnswers contract -----------------------------------------


class _PreventDefault(Exception):
    pass


def _make_instance(regulator='sec', cik='0000320193'):
    inst = IInstance()
    inst.IGlobal = _iglobal_module.IGlobal()
    inst.IGlobal.beginGlobal()
    # The regulator and the company are the call's settings
    inst.settings = types.SimpleNamespace(regulator_type=regulator, cik=cik)
    inst.instance = MagicMock()
    inst.preventDefault = MagicMock(side_effect=_PreventDefault)
    return inst


def _answer(payload: dict):
    answer = MagicMock()
    answer.isJson.return_value = True
    answer.getJson.return_value = payload
    answer.getText.return_value = json.dumps(payload)
    return answer


def test_write_answers_match_does_not_emit_explicitly():
    """Returning normally lets the engine forward once. An extra writeAnswers is a double-emit."""
    inst = _make_instance()
    payload = {
        'concept': 'AccountsPayableCurrent',
        'value': '$69,860,000,000',
        'form': '10-K',
        'fy': 2025,
    }
    with patch.object(_iinstance_module, 'query_sec', return_value=[69860000000.0]):
        inst.writeAnswers(_answer(payload))
    inst.instance.writeAnswers.assert_not_called()
    inst.preventDefault.assert_not_called()


def test_write_answers_forwards_explicit_start_filter():
    inst = _make_instance()
    payload = {
        'concept': 'RevenueFromContractWithCustomerExcludingAssessedTax',
        'value': '$95,359,000,000',
        'form': '10-Q',
        'fy': 2025,
        'fp': 'Q2',
        'start': '2024-12-29',
        'end': '2025-03-29',
        'unit': 'USD',
    }
    with patch.object(_iinstance_module, 'query_sec', return_value=[95359000000.0]) as query:
        inst.writeAnswers(_answer(payload))

    query.assert_called_once_with(
        payload['concept'],
        cik='0000320193',
        filters={
            'form': '10-Q',
            'fy': 2025,
            'fp': 'Q2',
            'start': '2024-12-29',
            'end': '2025-03-29',
            'unit': 'USD',
        },
        submission_cache=inst.IGlobal.submission_cache_for('0000320193'),
        session=inst.IGlobal.session,
    )
    inst.preventDefault.assert_not_called()


def test_write_answers_mismatch_abstains():
    inst = _make_instance()
    payload = {
        'concept': 'AccountsPayableCurrent',
        'value': '$999,000',
        'form': '10-K',
        'fy': 2025,
    }
    with patch.object(_iinstance_module, 'query_sec', return_value=[69860000000.0]):
        with pytest.raises(_PreventDefault):
            inst.writeAnswers(_answer(payload))
    inst.instance.writeAnswers.assert_not_called()


def test_write_answers_without_period_abstains():
    inst = _make_instance()
    payload = {'concept': 'AccountsPayableCurrent', 'value': '$69,860,000,000'}
    with patch.object(_iinstance_module, 'query_sec') as query:
        with pytest.raises(_PreventDefault):
            inst.writeAnswers(_answer(payload))
    query.assert_not_called()


def test_write_answers_with_only_unit_abstains_before_querying():
    inst = _make_instance()
    payload = {
        'concept': 'AccountsPayableCurrent',
        'value': '$69,860,000,000',
        'unit': 'USD',
    }
    with patch.object(_iinstance_module, 'query_sec', return_value=[69860000000.0]) as query:
        with pytest.raises(_PreventDefault):
            inst.writeAnswers(_answer(payload))
    query.assert_not_called()


def test_write_answers_unknown_regulator_does_not_look_like_connector_error():
    inst = _make_instance(regulator='ifrs')
    payload = {
        'concept': 'AccountsPayableCurrent',
        'value': '$69,860,000,000',
        'form': '10-K',
        'fy': 2025,
    }
    with patch.object(_iinstance_module, 'query_sec') as query:
        with pytest.raises(_PreventDefault):
            inst.writeAnswers(_answer(payload))
    query.assert_not_called()


def test_write_answers_historical_value_wrong_year_abstains():
    inst = _make_instance()
    # 2010 10-K value must not verify a FY2025 claim.
    payload = {
        'concept': 'AccountsPayableCurrent',
        'value': '$5,520,000,000',
        'form': '10-K',
        'fy': 2025,
    }
    with patch.object(_iinstance_module, 'query_sec', return_value=[69860000000.0]):
        with pytest.raises(_PreventDefault):
            inst.writeAnswers(_answer(payload))


# --- Answers of items -----------------------------------------------------------
#
# A real Answer (a list of items): one with no text to check passes through; one
# whose text is the figure is checked and, on a match, forwarded whole.


def _image(path='.tmp/run-1/chart.png'):
    """One image item, stored by path."""
    from ai.common.schema import ImageItem, MediaValue

    return ImageItem(value=MediaValue(mimeType='image/png', path=path))


def test_an_answer_with_only_media_passes_through_unchecked():
    """No text and no JSON: nothing to check, so the engine forwards it as it arrived (no abstain, no query)."""
    from ai.common.schema import Answer

    inst = _make_instance()
    answer = Answer()
    answer.setItems([_image(), _image('.tmp/run-1/second.png')])

    with patch.object(_iinstance_module, 'query_sec') as query:
        inst.writeAnswers(answer)

    query.assert_not_called()
    inst.preventDefault.assert_not_called()
    inst.instance.writeAnswers.assert_not_called()
    assert [item.value.path for item in answer.items()] == ['.tmp/run-1/chart.png', '.tmp/run-1/second.png']


def test_a_failed_calls_answer_passes_through_with_its_error():
    """An answer with an error and no content is not the node's to drop: the caller must see the error."""
    from ai.common.schema import Answer, AnswerError

    inst = _make_instance()
    answer = Answer(error=AnswerError(code='provider_error', message='the model failed'))

    with patch.object(_iinstance_module, 'query_sec') as query:
        inst.writeAnswers(answer)

    query.assert_not_called()
    inst.preventDefault.assert_not_called()
    assert answer.error.message == 'the model failed'


def test_a_matching_answer_of_text_image_text_is_forwarded_whole_and_in_order():
    """The figure's JSON is the text items joined; on a match the answer goes on with the image between them."""
    from ai.common.schema import Answer, TextItem

    inst = _make_instance()
    answer = Answer()
    answer.tokens = {'input': 5, 'output': 3}
    answer.setItems(
        [
            TextItem(value='{"concept": "AccountsPayableCurrent", '),
            _image(),
            TextItem(value='"value": "$69,860,000,000", "form": "10-K", "fy": 2025}'),
        ]
    )

    with patch.object(_iinstance_module, 'query_sec', return_value=[69860000000.0]):
        inst.writeAnswers(answer)

    inst.preventDefault.assert_not_called()
    inst.instance.writeAnswers.assert_not_called()
    assert [item.type for item in answer.items()] == ['text', 'image', 'text']
    assert (answer.stopReason, answer.tokens) == ('end_turn', {'input': 5, 'output': 3})


def test_prose_with_an_image_still_abstains():
    """Text that is not the figure's JSON still fails the check: the image does not carry it through."""
    from ai.common.schema import Answer, TextItem

    inst = _make_instance()
    answer = Answer()
    answer.setItems([TextItem(value='Here is the chart.'), _image()])

    with pytest.raises(_PreventDefault):
        inst.writeAnswers(answer)


# --- What the engine log carries ----------------------------------------------
#
# The value is the answer's content: a log line names the outcome, the regulator
# and the concept, never the value.

#: A value whose digits appear in no outcome line, and the number it reads as.
_SENTINEL_VALUE, _SENTINEL_NUMBER = '$987,654,321', 987654321.0


@pytest.mark.parametrize(
    ('concept', 'value', 'official', 'outcome'),
    [
        ('AccountsPayableCurrent', 'SENTINEL-QX7-not-a-number', None, 'is not a number'),
        ('AccountsPayableCurrent', _SENTINEL_VALUE, [], 'was found'),
        ('AccountsPayableCurrent', _SENTINEL_VALUE, [1.0], 'value mismatch'),
        ('AccountsPayableCurrent', _SENTINEL_VALUE, [_SENTINEL_NUMBER], 'Authoritative match'),
        ('SENTINEL-QX7 the answer text', _SENTINEL_VALUE, [1.0], 'value mismatch'),
    ],
)
def test_the_log_carries_the_outcome_and_never_the_value(concept, value, official, outcome):
    inst = _make_instance()
    lines = []
    payload = {'concept': concept, 'value': value, 'form': '10-K', 'fy': 2025}
    with (
        patch.object(_iinstance_module, 'warning', side_effect=lambda message: lines.append(message)),
        patch.object(_iinstance_module, 'debug', side_effect=lambda message: lines.append(message)),
        patch.object(_iinstance_module, 'query_sec', return_value=official),
    ):
        try:
            inst.writeAnswers(_answer(payload))
        except _PreventDefault:
            pass

    logged = ' '.join(lines)
    assert outcome in logged
    assert '987' not in logged and 'QX7' not in logged
    if concept == 'AccountsPayableCurrent':
        assert 'concept AccountsPayableCurrent' in logged
    else:
        assert f'a concept of {len(concept)} characters' in logged


# --- The call's CIK -----------------------------------------------------------
#
# The CIK is a per-call setting: the instance pads it before it queries, and
# the control keeps one bounded submission cache per company.

_PERIOD_PAYLOAD = {'concept': 'AccountsPayableCurrent', 'value': '$1', 'form': '10-K', 'fy': 2025}


def _queried_cik(cik):
    """The CIK one call with this setting sends to the SEC connector."""
    inst = _make_instance(cik=cik)
    with patch.object(_iinstance_module, 'query_sec', return_value=[1.0]) as query:
        inst.writeAnswers(_answer(_PERIOD_PAYLOAD))
    return query.call_args.kwargs['cik']


def test_blank_cik_is_not_zero_padded_to_truthy():
    assert _queried_cik('') == ''


def test_numeric_cik_is_zero_padded():
    assert _queried_cik(' 320193 ') == '0000320193'


def test_a_cookie_set_on_a_redirect_does_not_reach_the_host_it_redirects_to():
    """The hop is the half a session's own policy never covered, and this reads the real hop.

    ``requests`` prepares every request with a cookie store of its own under the DEFAULT policy,
    so a 302's ``Set-Cookie`` was extracted into THAT store and sent on to the host the redirect
    named, while the session's own store stayed empty. This node's session now holds every store
    it makes to the refusing policy, so neither the hop nor a later call carries one.
    """
    redirect_server = _redirect_helper().redirect_server

    iglobal = _iglobal_module.IGlobal()
    iglobal.beginGlobal()
    try:
        with redirect_server() as (base, seen):
            assert iglobal.session.get(base + '/login', timeout=5).status_code == 200
        assert seen == [('/login', None), ('/home', None)]
        assert len(iglobal.session.cookies) == 0
    finally:
        iglobal.endGlobal()


def test_the_control_keeps_a_bounded_cache_per_company():
    iglobal = _iglobal_module.IGlobal()
    iglobal.beginGlobal()
    first = iglobal.submission_cache_for('0000000001')
    assert iglobal.submission_cache_for('0000000001') is first
    for n in range(2, 2 + _iglobal_module.MAX_COMPANIES):
        iglobal.submission_cache_for(f'{n:010d}')
    # The oldest company was dropped past the bound; asking again starts it empty
    assert iglobal.submission_cache_for('0000000001') is not first
    iglobal.endGlobal()


# --- One IGlobal shared by several callers ------------------------------------
#
# The engine gives every caller whose resolved configuration is identical the
# same IGlobal, across organizations. Its cache may hold only the SEC's public
# responses, keyed by the CIK and the shard name, and only for a bounded time.

_PAYLOAD_OF_TWO = {'concept': 'Revenue', 'value': '2', 'form': '10-K', 'fy': 2025}


class _Clock:
    """A monotonic clock the tests move by hand."""

    def __init__(self):
        """Start at an arbitrary reading."""
        self.now = 1000.0

    def monotonic(self):
        """The current reading, in seconds."""
        return self.now


@pytest.fixture
def clock(monkeypatch):
    """Make the IGlobal read a clock the test moves, so expiry is tested without waiting."""
    # The IGlobal reads time.monotonic from its own module, so that name is the one replaced
    fake = _Clock()
    monkeypatch.setattr(_iglobal_module, 'time', types.SimpleNamespace(monotonic=fake.monotonic))
    return fake


def _sec_response(payload):
    """One mocked SEC HTTP response whose JSON body is ``payload``."""
    # A 200 that raises nothing and answers its JSON, the three things the connector reads
    result = MagicMock()
    result.status_code = 200
    result.raise_for_status.return_value = None
    result.json.return_value = payload
    return result


def _concept(accession):
    """A company-concept body with one FY2025 10-K fact of value 2, filed under ``accession``."""
    return {'units': {'USD': [{'end': '2025-12-31', 'val': 2, 'accn': accession, 'fy': 2025, 'form': '10-K'}]}}


def _index(accession):
    """A submission index whose recent filings give ``accession`` the fact's end date as its report date."""
    return {'filings': {'recent': {'accessionNumber': [accession], 'reportDate': ['2025-12-31']}, 'files': []}}


def _caller_instance(iglobal, cik, user, org):
    """One caller's instance (``user`` in ``org``) on the shared ``iglobal``, its call asking about ``cik``."""
    # Bound to the one shared IGlobal, as the engine binds every caller of the configuration
    inst = IInstance()
    inst.IGlobal = iglobal

    # The caller names who the binding serves (the node may read it for logs, never store by it),
    # the settings are this call's, and an abstain raises so a test sees it
    inst.caller = types.SimpleNamespace(userId=user, orgId=org, controlId='')
    inst.settings = types.SimpleNamespace(regulator_type='sec', cik=cik)
    inst.instance = MagicMock()
    inst.preventDefault = MagicMock(side_effect=_PreventDefault)
    return inst


def test_two_callers_on_one_global_leave_only_public_sec_data_on_it(clock):
    """Two callers of different organizations leave only the SEC's responses, keyed by CIK, on the IGlobal."""
    # Step 1: one IGlobal, two callers in different organizations asking about different companies
    iglobal = _iglobal_module.IGlobal()
    iglobal.beginGlobal()
    alice = _caller_instance(iglobal, '320193', 'user-a', 'org-a')
    bob = _caller_instance(iglobal, '789019', 'user-b', 'org-b')

    # Step 2: each verifies one answer; the SEC answers each concept query, then that company's index
    responses = [_concept('a-1'), _index('a-1'), _concept('b-1'), _index('b-1')]
    with patch.object(requests.Session, 'get', side_effect=[_sec_response(r) for r in responses]):
        alice.writeAnswers(_answer(_PAYLOAD_OF_TWO))
        bob.writeAnswers(_answer(_PAYLOAD_OF_TWO))
    alice.preventDefault.assert_not_called()
    bob.preventDefault.assert_not_called()

    # Step 3: the IGlobal holds its HTTP session, its lock and the cache and nothing else, and the cache
    # is keyed by CIK alone
    assert set(vars(iglobal)) == {'session', '_lock', '_submissions'}
    assert list(iglobal._submissions) == ['0000320193', '0000789019']

    # Step 4: each company's entry is that company's SEC index under its SEC key; no caller identity,
    # answer or filter of either call appears anywhere in what the IGlobal keeps
    for cik, (_, cache) in iglobal._submissions.items():
        assert set(cache) == {('index', cik)}
    kept = repr(iglobal._submissions)
    for private in ('user-a', 'org-a', 'user-b', 'org-b', 'Revenue', '10-K'):
        assert private not in kept


def test_callers_share_a_companys_index_only_while_it_is_young(clock):
    """A second caller reuses a company's public index by its CIK; past MAX_AGE_SECONDS the SEC is asked again."""
    # Step 1: three callers of one IGlobal, all asking about the same company
    iglobal = _iglobal_module.IGlobal()
    iglobal.beginGlobal()
    first, second, third = (_caller_instance(iglobal, '320193', f'user-{n}', f'org-{n}') for n in range(3))

    # Step 2: the first call fetches concept and index; the second, inside the age, fetches only its
    # concept; the third, past the age, fetches concept and index again
    responses = [_concept('x-1'), _index('x-1'), _concept('x-1'), _concept('x-1'), _index('x-1')]
    with patch.object(requests.Session, 'get', side_effect=[_sec_response(r) for r in responses]) as get:
        first.writeAnswers(_answer(_PAYLOAD_OF_TWO))
        clock.now += _iglobal_module.MAX_AGE_SECONDS - 1
        second.writeAnswers(_answer(_PAYLOAD_OF_TWO))
        clock.now += 2
        third.writeAnswers(_answer(_PAYLOAD_OF_TWO))

    # Step 3: the index was fetched twice in five requests, and every call verified its answer
    urls = [call.args[0] for call in get.call_args_list]
    assert get.call_count == 5
    assert sum('/submissions/CIK0000320193.json' in url for url in urls) == 2
    for inst in (first, second, third):
        inst.preventDefault.assert_not_called()


def test_an_expired_company_starts_empty_without_growing_the_bound(clock):
    """An entry older than MAX_AGE_SECONDS is replaced in place by an empty cache, which is then reused."""
    # Step 1: a company's cache holds something fetched now
    iglobal = _iglobal_module.IGlobal()
    iglobal.beginGlobal()
    stale = iglobal.submission_cache_for('0000000001')
    stale[('index', '0000000001')] = 'fetched long ago'

    # Step 2: once it reaches the age it is not handed out again; the company starts an empty cache
    clock.now += _iglobal_module.MAX_AGE_SECONDS
    fresh = iglobal.submission_cache_for('0000000001')
    assert fresh is not stale and fresh == {}

    # Step 3: the replacement takes the old entry's place and is reused while it is young
    assert len(iglobal._submissions) == 1
    assert iglobal.submission_cache_for('0000000001') is fresh
    iglobal.endGlobal()


def test_sec_session_is_built_once_at_start_and_closed_at_end():
    """Two callers' SEC requests go through the one session beginGlobal opened; endGlobal closes it."""
    # Step 1: one IGlobal and its session, which ignores the engine's environment
    iglobal = _iglobal_module.IGlobal()
    iglobal.beginGlobal()
    session = iglobal.session
    assert isinstance(session, requests.Session)
    assert session.trust_env is False
    # It keeps no cookie: its jar's policy allows no domain, so nothing of one call reaches the next
    assert session.cookies._policy.allowed_domains() == ()

    # Step 2: two callers each verify an answer; every request goes through that session
    first = _caller_instance(iglobal, '320193', 'user-1', 'org-1')
    second = _caller_instance(iglobal, '789019', 'user-2', 'org-2')
    responses = [_concept('a-1'), _index('a-1'), _concept('b-1'), _index('b-1')]
    with patch.object(session, 'get', side_effect=[_sec_response(r) for r in responses]) as get:
        first.writeAnswers(_answer(_PAYLOAD_OF_TWO))
        second.writeAnswers(_answer(_PAYLOAD_OF_TWO))
    assert get.call_count == 4
    assert iglobal.session is session

    # Step 3: endGlobal closes the session and drops it
    with patch.object(session, 'close') as close:
        iglobal.endGlobal()
    close.assert_called_once_with()
    assert iglobal.session is None
