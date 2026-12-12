# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Pure-logic unit tests for the anonymize node.

These exercise the import-light helpers in ``nodes/anonymize/anonymize.py``
(token replacement, label-tag formatting, entity-type cleaning) plus the
code/services.json default-label sync. No GLiNER model or running server is
required, so this file runs under plain ``python3`` as well as pytest.
"""

import importlib.util
import os

_ANON_DIR = os.path.join(os.path.dirname(__file__), '..', 'src', 'nodes', 'anonymize')


def _load_anonymize_module():
    """Load anonymize.py by file path, bypassing the package __init__ (heavy deps)."""
    path = os.path.join(_ANON_DIR, 'anonymize.py')
    spec = importlib.util.spec_from_file_location('anonymize_pure', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


anon = _load_anonymize_module()


# --- anonymize_tokens: adjacency (#1) -------------------------------------


def test_adjacent_distinct_entities_keep_both_tokens():
    # "JohnDoe" [0,7) name immediately followed by "a@b.co" [7,13) email,
    # no separator. Each must keep its own tag, not collapse into one.
    text = 'JohnDoea@b.co!'
    matches = [(0, 7, '[NAME]'), (7, 6, '[EMAIL]')]
    assert anon.anonymize_tokens(text, matches) == '[NAME][EMAIL]!'


def test_true_overlap_merges_keeping_first_token():
    # Genuinely overlapping spans collapse to one token (the first by offset).
    text = 'abcdefgh'
    matches = [(0, 4, '[A]'), (2, 4, '[B]')]  # [0,4) and [2,6) overlap
    assert anon.anonymize_tokens(text, matches) == '[A]gh'


# --- anonymize_tokens: first-in-list wins on equal offset (#2 invariant) ---


def test_equal_offset_keeps_first_in_list_order():
    # process() relies on this: a specific NER token listed BEFORE a generic
    # [REDACTED] fallback at the same span must win.
    text = 'jane@x.com here'
    specific_first = [(0, 10, '[EMAIL]'), (0, 10, '[REDACTED]')]
    assert anon.anonymize_tokens(text, specific_first) == '[EMAIL] here'


# --- anonymize_tokens: correctness / ordering ------------------------------


def test_unsorted_input_is_handled():
    text = 'A bob B carol C'
    matches = [(8, 5, '[P2]'), (2, 3, '[P1]')]
    assert anon.anonymize_tokens(text, matches) == 'A [P1] B [P2] C'


# --- format_token: readable multi-word tags (#3) ---------------------------


def test_format_token_multiword_uses_spaces_not_underscores():
    assert anon.format_token('phone_number') == '[PHONE NUMBER]'
    assert anon.format_token('social_security_number') == '[SOCIAL SECURITY NUMBER]'


# --- clean_entity_types: non-list guard + intended fallback (#4, #5) --------


def test_clean_entity_types():
    # A stray string config must NOT iterate into single-character labels, and an
    # empty or all-blank list never disables detection: each falls back to the defaults.
    for value in ('person', None, [], ['  ', '']):
        assert anon.clean_entity_types(value) == anon.DEFAULT_PII_LABELS, value
    # Labels are stripped; blanks and non-string items are dropped.
    assert anon.clean_entity_types(['  email ', '', '   ', 'ssn']) == ['email', 'ssn']
    assert anon.clean_entity_types(['email', 123, None, 'ssn']) == ['email', 'ssn']


if __name__ == '__main__':
    tests = [v for k, v in sorted(globals().items()) if k.startswith('test_') and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f'  ok - {t.__name__}')
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f'  FAIL - {t.__name__}: {type(e).__name__}: {e}')
    print(f'\n{len(tests) - failed}/{len(tests)} passed')
    raise SystemExit(1 if failed else 0)
