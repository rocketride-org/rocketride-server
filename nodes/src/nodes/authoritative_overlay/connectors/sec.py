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

import re
from collections.abc import Callable
from typing import cast
from urllib.parse import quote

import requests
from rocketlib import debug, warning

# SEC fair-access policy asks for a contact so they can reach operators before throttling.
_SEC_USER_AGENT = 'RocketRide Authoritative Overlay support@rocketride.org'
_SUBMISSIONS_URL = 'https://data.sec.gov/submissions'

PERIOD_SCOPE_KEYS = ('form', 'fy', 'fp', 'start', 'end', 'frame')
PERIOD_FILTER_KEYS = (*PERIOD_SCOPE_KEYS, 'unit')
_MAX_HISTORICAL_FILES = 4

#: The shape of a us-gaap concept name (``AccountsPayableCurrent``): the only concept the SEC URL or a log line takes.
CONCEPT_NAME = re.compile(r'[A-Za-z][A-Za-z0-9_]{0,199}')


def concept_label(concept: str) -> str:
    """Name the concept for a log line: a us-gaap concept name as it is, anything else by its length only.

    The concept arrives in the answer, so text that is not a concept name is
    the answer's own content and never reaches the engine log.
    """
    if CONCEPT_NAME.fullmatch(concept):
        return f'concept {concept}'
    return f'a concept of {len(concept)} characters that is not a us-gaap concept name'


def has_period_scope(filters: dict) -> bool:
    """Return whether filters identify at least part of a filing period."""
    return any(key in filters for key in PERIOD_SCOPE_KEYS)


def _coerce_filter_value(key: str, value):
    """Normalize a filter for comparison with an SEC measurement field."""
    if key == 'fy':
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    return str(value).strip().lower()


def _measurement_matches(measurement: dict, unit: str, filters: dict) -> bool:
    """Return True when a company-concept measurement satisfies every provided filter."""
    if 'unit' in filters and str(unit) != str(filters['unit']):
        return False
    for key in PERIOD_SCOPE_KEYS:
        if key not in filters:
            continue
        expected = _coerce_filter_value(key, filters[key])
        actual_raw = measurement.get(key)
        if expected is None or actual_raw is None:
            return False
        actual = _coerce_filter_value(key, actual_raw)
        if actual != expected:
            return False
    return True


def _matching_measurements(units: dict, filters: dict):
    """Yield SEC measurements satisfying the caller's explicit filters."""
    for unit, measurements in (units or {}).items():
        if not isinstance(measurements, list):
            continue
        for measurement in measurements:
            if isinstance(measurement, dict) and _measurement_matches(measurement, unit, filters):
                yield measurement


def _report_dates(payload: dict) -> dict[str, str]:
    """Extract accession -> report date pairs from a submissions response."""
    rows = payload.get('filings', {}).get('recent', payload) if isinstance(payload, dict) else {}
    if not isinstance(rows, dict):
        return {}
    accessions = rows.get('accessionNumber', [])
    dates = rows.get('reportDate', [])
    if not isinstance(accessions, list) or not isinstance(dates, list):
        return {}
    return {
        str(accession): str(report_date)
        for accession, report_date in zip(accessions, dates)
        if accession not in (None, '') and report_date not in (None, '')
    }


def _load_submission_index(
    session: requests.Session,
    cik: str,
    cache: dict[tuple[str, str], object] | None = None,
) -> tuple[dict[str, str], tuple[dict[str, str], ...]]:
    """Load the mutable recent-filing index and historical shard metadata."""
    cache_key = ('index', cik)
    if cache is not None and cache_key in cache:
        return cast(tuple[dict[str, str], tuple[dict[str, str], ...]], cache[cache_key])

    response = session.get(
        f'{_SUBMISSIONS_URL}/CIK{cik}.json',
        headers={'User-Agent': _SEC_USER_AGENT},
        timeout=10,
    )
    response.raise_for_status()
    payload = response.json()
    files = payload.get('filings', {}).get('files', []) if isinstance(payload, dict) else []
    files = tuple(
        {key: str(item[key]) for key in ('name', 'filingFrom', 'filingTo') if item.get(key) not in (None, '')}
        for item in files
        if isinstance(item, dict) and isinstance(item.get('name'), str) and item['name'].endswith('.json')
    )
    result = (_report_dates(payload), files)
    if cache is not None:
        cache[cache_key] = result
    return result


def _load_submission_file(
    session: requests.Session, name: str, cache: dict[tuple[str, str], object] | None = None
) -> dict[str, str]:
    """Load current report dates from one SEC historical-submissions shard.

    The SEC can update a same-named shard as filings roll out of the recent
    index, so this response is cached only in a cache the caller provides and
    bounds in time (the node's IGlobal replaces a company's cache after
    ``MAX_AGE_SECONDS``), never for the process lifetime.
    """
    cache_key = ('file', name)
    if cache is not None and cache_key in cache:
        return cast(dict[str, str], cache[cache_key])

    response = session.get(
        f'{_SUBMISSIONS_URL}/{name}',
        headers={'User-Agent': _SEC_USER_AGENT},
        timeout=10,
    )
    response.raise_for_status()
    result = _report_dates(response.json())
    if cache is not None:
        cache[cache_key] = result
    return result


def _accession_year(accession: str) -> int | None:
    """Extract the four-digit filing year encoded in an SEC accession number."""
    parts = accession.split('-')
    if len(parts) < 2 or len(parts[0]) != 10 or len(parts[1]) != 2 or not parts[1].isdigit():
        return None
    short_year = int(parts[1])
    return 1900 + short_year if short_year >= 90 else 2000 + short_year


def _candidate_submission_files(files: tuple[dict[str, str], ...], accessions: set[str]) -> tuple[str, ...]:
    """Choose a bounded set of historical shards that can contain accessions."""
    years = {year for accession in accessions if (year := _accession_year(accession)) is not None}
    ranged: list[str] = []
    unranged: list[str] = []
    for item in files:
        name = item['name']
        start = item.get('filingFrom', '')
        end = item.get('filingTo', '')
        if len(start) >= 4 and len(end) >= 4 and start[:4].isdigit() and end[:4].isdigit():
            if any(int(start[:4]) <= year <= int(end[:4]) for year in years):
                ranged.append(name)
        else:
            unranged.append(name)

    candidates = (ranged or unranged) if years else [item['name'] for item in files]
    return tuple(candidates[:_MAX_HISTORICAL_FILES])


def _resolve_report_dates(
    session: requests.Session,
    cik: str,
    accessions: set[str],
    cache: dict[tuple[str, str], object] | None = None,
) -> dict[str, str]:
    """Resolve only the filing accessions needed to scope the selected facts."""
    recent, files = _load_submission_index(session, cik, cache)
    resolved = {accession: recent[accession] for accession in accessions if accession in recent}
    missing = accessions - resolved.keys()
    for name in _candidate_submission_files(files, set(missing)):
        if not missing:
            break
        older = _load_submission_file(session, name, cache)
        for accession in tuple(missing):
            if accession in older:
                resolved[accession] = older[accession]
                missing.remove(accession)
    return resolved


def select_official_values(
    units: dict,
    filters: dict | None,
    report_dates: dict[str, str] | None = None,
    *,
    report_date_resolver: Callable[[set[str]], dict[str, str]] | None = None,
) -> list[float]:
    """Pick numeric values from a company-concept `units` map, scoped by period filters.

    Matching is fail-closed: callers must provide a filing-period selector, and
    implicit periods require accession-to-report-date metadata. ``unit`` may
    narrow a scoped lookup but does not establish a period by itself.
    """
    active = {k: v for k, v in (filters or {}).items() if v not in (None, '')}
    if not has_period_scope(active):
        return []

    needs_report_date = 'end' not in active and 'frame' not in active
    matches = list(_matching_measurements(units, active))
    if not matches:
        return []

    # SEC fy/fp describe the filing, not each fact's own reporting period. A
    # 10-K therefore gives its comparative prior-year facts the current filing's
    # fy/fp too. Unless the caller explicitly chose an end/frame, keep only the
    # facts ending on the filing's authoritative reportDate.
    if needs_report_date:
        if any(item.get('accn') in (None, '') for item in matches):
            return []
        accessions = {str(item['accn']) for item in matches}
        if report_dates is None:
            if report_date_resolver is None:
                return []
            report_dates = report_date_resolver(accessions)
        if not accessions or any(accession not in report_dates for accession in accessions):
            return []
        filing_dates = {report_dates[accession] for accession in accessions}
        if len(filing_dates) != 1:
            return []
        report_date = next(iter(filing_dates))
        matches = [item for item in matches if str(item.get('end', '')) == report_date]

    # One filing can contain both quarter-only and year-to-date facts ending on
    # the same report date. Never let either value verify an underspecified
    # claim: an explicit start/frame can disambiguate, otherwise abstain.
    periods = {(item.get('start'), item.get('end')) for item in matches}
    if len(periods) > 1:
        return []

    values: list[float] = []
    for measurement in matches:
        val = measurement.get('val')
        if val is None:
            return []
        try:
            values.append(float(val))
        except (TypeError, ValueError):
            return []
    # Different filings can publish conflicting values for the same period
    # after a restatement. Without an explicit filing-version selector there
    # is no authoritative way to choose one, so fail closed.
    if len(set(values)) > 1:
        return []
    return values


def query_sec(
    concept: str,
    cik: str,
    filters: dict | None = None,
    submission_cache: dict[tuple[str, str], object] | None = None,
    *,
    session: requests.Session,
):
    """Query the US SEC EDGAR company-concept API for a us-gaap concept.

    Every request goes through ``session``, the HTTP session the node's IGlobal
    opened at start.

    Returns the list of values that match `filters`, or None if the query fails.
    An empty list means the query succeeded but nothing matched the period scope.
    """
    if not cik:
        warning('SEC EDGAR requires a CIK.')
        return None

    # The concept is one segment of the URL's path, and it comes from the answer:
    # anything but a us-gaap concept name ('/', '..', '?') could reach another
    # path or a query string, so it is refused before any request is made.
    if not CONCEPT_NAME.fullmatch(concept):
        warning(
            f'SEC EDGAR was not queried: the answer gives {concept_label(concept)}. '
            'Give the us-gaap concept name alone, such as AccountsPayableCurrent.'
        )
        return None

    active = {k: v for k, v in (filters or {}).items() if v not in (None, '')}
    if not has_period_scope(active):
        return []

    # Encoded as one segment as well: a name of this shape is unchanged by it
    segment = quote(concept, safe='')
    url = f'https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/us-gaap/{segment}.json'
    headers = {'User-Agent': _SEC_USER_AGENT}

    try:
        response = session.get(url, headers=headers, timeout=10)

        if response.status_code == 404:
            debug(f'US SEC {concept_label(concept)} not found for CIK {cik}')
            return None

        response.raise_for_status()
        data = response.json()
        units = data.get('units', {})

        if 'end' in active or 'frame' in active:
            return select_official_values(units, active)

        return select_official_values(
            units,
            active,
            report_date_resolver=lambda accessions: _resolve_report_dates(session, cik, accessions, submission_cache),
        )
    except requests.exceptions.RequestException as e:
        # Not the exception's text: it carries the URL it requested, the concept inside it
        status = getattr(getattr(e, 'response', None), 'status_code', None)
        said = f'HTTP {status}' if status else type(e).__name__
        warning(f'US SEC API query for {concept_label(concept)} failed ({said})')
        return None
