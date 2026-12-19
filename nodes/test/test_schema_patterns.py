# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Every ``pattern`` a node ships compiles, and every default it ships satisfies its own.

The resolver holds a value to the form its schema asks for. Several ways that check could be worth
nothing, and none of them would announce itself:

* **a pattern that does not compile.** The resolver cannot refuse a save over a defect in the
  schema -- that would make a node unusable for a mistake its author made -- so it lets the value
  through. Which means an uncompilable pattern checks NOTHING, quietly, for as long as it is
  there. It is caught here, where it can be fixed.
* **a default its own pattern refuses.** Every new node of that type starts with that value, so
  the form check would refuse the node the editor just created.
* **a pattern that is not anchored.** The resolver searches, because that is what ``pattern`` means
  in JSON Schema, so an unanchored pattern takes any value with something acceptable buried in it.
* **a pattern the two engines read differently.** The same text is read by Python here and by
  ECMAScript in the node panel, and a handful of constructs mean different things in the two. One of
  them in a pattern means the panel approves what the save refuses, or the reverse.
* **a pattern that is expensive.** The value comes from whoever saved the config, so a pattern
  whose cost grows faster than the value's length is time anyone can take from the resolver.

These read the engine's own parse of each ``services.json`` (``getServiceDefinition``), not a
JSON parse of the file: the files carry comments, and a second parser would be a second answer to
what the schema says.
"""

import json
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from .framework.discovery import _parse_service_json

#: The node packages, as the tree ships them.
NODES = Path(__file__).resolve().parents[1] / 'src' / 'nodes'


def _node_schemas():
    """Every node package that ships a services.json, by name."""
    return sorted(p.parent.name for p in NODES.glob('*/services.json'))


def _node_names():
    """The name each package's services.json gives its node (its ``protocol`` without ``://``)."""
    found = []
    for package in _node_schemas():
        service = _parse_service_json(str(NODES / package / 'services.json'))
        if service and isinstance(service.get('protocol'), str):
            found.append(service['protocol'].split(':', 1)[0])
    return found


def _patterned_leaves(definition):
    """Every leaf carrying a ``pattern``, as ``(key, pattern, default)``.

    A node's properties are a mapping keyed by the stored path, so a leaf's name is the key its
    descriptor hangs under rather than a field inside it.
    """
    found = []

    def walk(obj, name=None):
        if isinstance(obj, dict):
            if isinstance(obj.get('pattern'), str) and name:
                found.append((name, obj['pattern'], obj.get('default')))
            for key, value in obj.items():
                walk(value, key if isinstance(key, str) else name)
        elif isinstance(obj, list):
            for value in obj:
                walk(value, name)

    walk(definition)
    return found


def _patterned_descriptors(definition):
    """Every leaf carrying a ``pattern``, as ``(key, descriptor)``, for members beyond the pattern."""
    found = []

    def walk(obj, name=None):
        if isinstance(obj, dict):
            if isinstance(obj.get('pattern'), str) and name:
                found.append((name, obj))
            for key, value in obj.items():
                walk(value, key if isinstance(key, str) else name)
        elif isinstance(obj, list):
            for value in obj:
                walk(value, name)

    walk(definition)
    return found


#: The longest pattern a person can be shown in place of a sentence. Past this a leaf says its form
#: in words with ``patternDescription``: the database nodes' scope pattern is 737 characters, and a
#: wall of regex where a sentence belongs is a worse answer than no check at all.
PATTERN_READABLE_LENGTH = 80


@pytest.mark.parametrize('logical_type', _node_schemas())
def test_every_pattern_compiles_and_its_default_fits_it(logical_type):
    """A node's schema patterns are usable, and its own defaults pass them."""
    definition = _parse_service_json(str(NODES / logical_type / 'services.json'))
    assert definition is not None, f'{logical_type}: its services.json could not be read at all'

    for key, pattern, default in _patterned_leaves(definition):
        try:
            compiled = re.compile(pattern)
        except re.error as e:
            pytest.fail(
                f'{logical_type}: the pattern on "{key}" does not compile ({e}), so it refuses '
                f'nothing and the form it describes is not enforced at all'
            )
        if isinstance(default, str) and default != '':
            assert compiled.search(default) is not None, (
                f'{logical_type}: the default of "{key}" does not satisfy the pattern on the same '
                f'leaf, so every new node of this type would be refused for its own default'
            )


def test_the_engine_reader_carries_a_leafs_pattern_description():
    """``patternDescription`` is a leaf member the engine's own reader has to keep, not drop.

    This asks the ENGINE for the schema -- ``rocketlib.getServiceSchema``, through the framework's
    ``service_schema`` -- and not the file. Reading the file would answer a different question: it
    would prove the member is written down, which nobody doubted, while the thing that matters is
    whether the descriptor the resolver and the panel are handed still carries it. The first version
    of this case read the file with a JSON parser and so could not have failed for the reason it
    gives, which is the whole point of asking the reader that is actually in the path.
    """
    import rocketlib

    carried, asked = {}, 0
    for logical_type in _node_names():
        # The engine registers a service by its logical type and knows only the ones it loaded, so a
        # node it does not register answers None and is not this case's business (a debug-only node
        # in a release build is one). What matters is that every schema the engine DOES hand out keeps the member, and the
        # count below refuses to let that become a loop over nothing.
        definition = rocketlib.getServiceSchema(logical_type)
        if definition is None:
            continue
        asked += 1
        for key, descriptor in _patterned_descriptors(definition):
            says = descriptor.get('patternDescription')
            if isinstance(says, str) and says:
                carried[f'{logical_type}:{key}'] = says

    assert asked, 'the engine resolved no schema at all, so this case asked nothing'
    assert carried, (
        f'none of the {asked} schemas the engine resolved carries a patternDescription, so either '
        f'the reader drops the member or no leaf declares one -- both make this check worthless'
    )
    for where, says in carried.items():
        assert says.startswith('must '), (
            f'{where}: the refusal reads "<field> <sentence>", so the sentence follows the field '
            f'name and begins with "must"; this one begins {says[:24]!r}'
        )


@pytest.mark.parametrize('logical_type', _node_schemas())
def test_a_pattern_too_long_to_read_says_its_form_in_words(logical_type):
    """What the person is shown when a value is refused has to be readable.

    The refusal prints the leaf's ``patternDescription`` when it has one and the pattern itself
    otherwise, so a long pattern without one puts hundreds of characters of regex where a sentence
    belongs. The engine's reader is what loads the member, and this is also the case that proves it
    does: a ``patternDescription`` that the reader dropped would read as absent here.
    """
    definition = _parse_service_json(str(NODES / logical_type / 'services.json'))
    assert definition is not None, f'{logical_type}: its services.json could not be read at all'

    for key, descriptor in _patterned_descriptors(definition):
        pattern = descriptor['pattern']
        says = descriptor.get('patternDescription')
        if len(pattern) <= PATTERN_READABLE_LENGTH:
            continue
        assert isinstance(says, str) and says, (
            f'{logical_type}: the pattern on "{key}" is {len(pattern)} characters, so a value it '
            f'refuses would be answered with all of it. Give the leaf a patternDescription saying '
            f'the form in words, following the field name ("must be ...").'
        )


@pytest.mark.parametrize('logical_type', _node_schemas())
def test_every_pattern_is_anchored_at_both_ends(logical_type):
    """The resolver searches, so an unanchored pattern checks far less than it looks like it does.

    ``^abc$`` and ``abc`` compile alike and read alike; under a search the second one also takes
    ``/etc/abc/..``. Anchoring is the difference between describing a value and describing something
    the value contains.
    """
    definition = _parse_service_json(str(NODES / logical_type / 'services.json'))
    assert definition is not None, f'{logical_type}: its services.json could not be read at all'

    for key, pattern, _ in _patterned_leaves(definition):
        assert pattern.startswith('^') and pattern.endswith('$'), (
            f'{logical_type}: the pattern on "{key}" is not anchored at both ends, so a search '
            f'takes any value that merely contains an acceptable part'
        )


#: The constructs Python and ECMAScript read differently, each with what it would cost. The panel
#: compiles the same text with the `u` flag, so a pattern that uses one of these is enforced
#: differently in the two places -- which is the one thing a shared pattern must not be.
DIVERGING_CONSTRUCTS = {
    r'\d': 'Unicode digits in Python, ASCII in ECMAScript',
    r'\D': 'the negation of \\d, so it diverges with it',
    r'\w': 'Unicode word characters in Python, ASCII in ECMAScript',
    r'\W': 'the negation of \\w, so it diverges with it',
    r'\s': 'different whitespace: ECMAScript adds U+FEFF and leaves out U+001C-001F and U+0085',
    r'\S': 'the negation of \\s, so it diverges with it',
    r'\b': 'a word boundary, which follows \\w and so diverges with it',
    r'\A': 'Python only: ECMAScript does not accept it',
    r'\Z': 'Python only: ECMAScript does not accept it',
    r'(?P<': 'Python only: ECMAScript writes a named group (?<name>...)',
    r'(?i': 'an inline flag: Python only, and the panel compiles with no flags but u',
    r'(?m': 'an inline flag: Python only, and the panel compiles with no flags but u',
    r'(?s': 'an inline flag: Python only, and the panel compiles with no flags but u',
    r'(?x': 'an inline flag: Python only, and the panel compiles with no flags but u',
}


@pytest.mark.parametrize('logical_type', _node_schemas())
def test_no_pattern_uses_a_construct_the_two_engines_read_differently(logical_type):
    """One text, two engines, so it must mean one thing.

    The patterns in this tree spell their whitespace out as a class for exactly this reason rather
    than writing ``\\s``. The remaining difference the two keep is Python's ``$``, which matches
    before a final newline where ECMAScript matches only at the end; it cannot be written out of a
    pattern, so it is pinned in the scope words' own test instead.
    """
    definition = _parse_service_json(str(NODES / logical_type / 'services.json'))
    assert definition is not None, f'{logical_type}: its services.json could not be read at all'

    for key, pattern, _ in _patterned_leaves(definition):
        for construct, why in DIVERGING_CONSTRUCTS.items():
            assert construct not in pattern, (
                f'{logical_type}: the pattern on "{key}" uses {construct}, which the node panel '
                f'reads differently -- {why}. Spell the characters out instead.'
            )


#: The values the two engines are asked about. Built to land on the seams of the patterns this tree
#: ships -- whitespace of both kinds, a separator, a character beyond the BMP, a trailing newline --
#: because a corpus of plain words would agree whatever either engine did.
_CROSS_ENGINE_VALUES = [
    '',
    'a',
    'rr:',
    'tenant:',
    '@org',
    '@me',
    '@team',
    '@spec',
    '@a name',
    '@a\tname',
    '@b \t',
    '@ name ',
    '=team/t1',
    '=team/t1\n',
    '@org\n',
    'a/b',
    'a\\b',
    '@中' * 3,
    '@\U0001f600',
    '@' + 'a' * 64,
    '@' + 'a' * 65,
    '@' + '\U0001f600' * 64,
    'created',
    'CREATED',
    'a b',
    ' ',
    '\t',
    '\n',
    '.',
    '..',
    '@.',
    '@..',
    'a' * 130,
    'x' * 24,
    'x' * 25,
]

_ASK_THE_OTHER_ENGINE = """
const fs = require('fs');
const input = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const out = {};
for (const [name, pattern] of Object.entries(input.patterns)) {
    try {
        const re = new RegExp(pattern, 'u');
        out[name] = { compiled: true, verdicts: input.values.map((v) => re.test(v)) };
    } catch (err) {
        out[name] = { compiled: false, error: String(err.message) };
    }
}
process.stdout.write(JSON.stringify(out));
"""


def test_every_pattern_reads_the_same_in_the_panel_engine(tmp_path):
    """One text, two engines: the node panel compiles the same pattern in ECMAScript with `u`.

    A pattern that means two things means the panel approves a value the save refuses, or refuses
    one the save would take -- and a person meets that as a form that will not submit for a reason
    it cannot explain. Asked rather than reasoned about: the patterns and the values go to node, and
    the verdicts come back to be compared with Python's.

    The one difference the two keep is Python's ``$``, which matches before a final newline where
    ECMAScript matches only at the end. It cannot be written out of a pattern, so it is allowed here
    for values ending in a newline, and Python is the more permissive side -- the panel never
    approves what the resolver refuses. The scope words' own test pins the case.
    """
    node = shutil.which('node')
    if node is None:
        pytest.skip('node is not on PATH, so the panel engine cannot be asked for its verdicts')

    patterns = {}
    for logical_type in _node_schemas():
        definition = _parse_service_json(str(NODES / logical_type / 'services.json'))
        assert definition is not None, f'{logical_type}: its services.json could not be read at all'
        for key, pattern, _ in _patterned_leaves(definition):
            patterns[f'{logical_type}:{key}'] = pattern
    assert patterns, 'no patterned leaf was found at all, so this test would pass by saying nothing'

    payload = tmp_path / 'patterns.json'
    payload.write_text(json.dumps({'patterns': patterns, 'values': _CROSS_ENGINE_VALUES}), encoding='utf-8')
    script = tmp_path / 'ask.js'
    script.write_text(_ASK_THE_OTHER_ENGINE, encoding='utf-8')

    run = subprocess.run([node, str(script), str(payload)], capture_output=True, timeout=120, check=False)
    assert run.returncode == 0, f'node exited {run.returncode}: {run.stderr.decode("utf-8", "replace")[:400]}'
    answers = json.loads(run.stdout.decode('utf-8'))

    for name, pattern in patterns.items():
        answer = answers[name]
        assert answer['compiled'], (
            f'{name}: the panel cannot compile this pattern ({answer.get("error")}), so the form '
            f'it describes is not enforced in the panel at all'
        )
        compiled = re.compile(pattern)
        for value, theirs in zip(_CROSS_ENGINE_VALUES, answer['verdicts']):
            ours = compiled.search(value) is not None
            if ours == theirs:
                continue
            assert value.endswith('\n') and ours and not theirs, (
                f'{name}: Python and the panel disagree about {value!r} '
                f'(python={ours}, panel={theirs}), and it is not the known newline difference'
            )


@pytest.mark.parametrize('logical_type', _node_schemas())
@pytest.mark.full
def test_every_pattern_answers_quickly_for_the_longest_value_it_will_be_given(logical_type):
    """A pattern is given whatever was saved, so its cost is part of its correctness.

    The resolver bounds the value before the search -- the leaf's own maxLength, else 1,024 -- so
    the longest value a pattern ever sees is known, and this asks each one how long it takes over a
    value of that length. The fillers are the characters that make a pattern of this shape
    expensive: whitespace, which several of these patterns can take in more than one place, and a
    plain letter.

    The bound is 0.1s per search against figures of 0.005s and below, so this fails on a pattern
    that grows faster than its value and not on a busy machine.
    """
    definition = _parse_service_json(str(NODES / logical_type / 'services.json'))
    assert definition is not None, f'{logical_type}: its services.json could not be read at all'

    for key, pattern, _ in _patterned_leaves(definition):
        compiled = re.compile(pattern)
        longest = 1024
        for filler in (' ', 'a', '\t', 'a ', '@ '):
            value = (filler * longest)[:longest]
            started = time.perf_counter()
            compiled.search(value)
            took = time.perf_counter() - started
            assert took < 0.1, (
                f'{logical_type}: the pattern on "{key}" took {took:.4f}s over {longest} '
                f'characters of {filler!r}, which is a cost that grows faster than the value'
            )
