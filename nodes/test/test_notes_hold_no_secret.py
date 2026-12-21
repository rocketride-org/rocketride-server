"""No status note carries a part of a node's secret: read from every node that publishes notes.

A note (``monitorUser``) goes into a run's status and its run log as the node wrote it. The server masks whole
secret values there, so a slice of one (a token's last characters, "so you can tell which bot it is") is shown as
written to everyone who reads the status. This reads the source of every node that calls ``monitorUser`` and
refuses a note built from a slice or a formatted piece of an attribute that holds a secret, so the next node
cannot do what the Telegram node did.
"""

import ast
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]

#: Where nodes live: the node sources, and the server-side bases nodes are built on
ROOTS = (REPO / 'nodes' / 'src' / 'nodes', REPO / 'packages' / 'ai' / 'src' / 'ai' / 'common')

#: A name that holds a secret, by the words nodes use for one
SECRET_WORDS = ('token', 'secret', 'password', 'passwd', 'apikey', 'api_key', 'credential', 'privatekey', 'private_key')


def _emitters():
    """Every Python file under the roots that calls ``monitorUser``, or the helper that calls it for the bases."""
    found = []
    for root in ROOTS:
        for path in sorted(root.rglob('*.py')):
            if '__pycache__' in path.parts:
                continue
            text = path.read_text(encoding='utf-8')
            if 'monitorUser(' in text or 'announce_open_tool(' in text:
                found.append(path)
    return found


def _names_a_secret(node: ast.AST) -> bool:
    """Whether an expression reads a name or attribute whose name says it holds a secret."""
    for part in ast.walk(node):
        name = part.attr if isinstance(part, ast.Attribute) else part.id if isinstance(part, ast.Name) else ''
        if any(word in name.lower().replace('-', '_') for word in SECRET_WORDS):
            return True
    return False


def _note_values(tree: ast.AST):
    """The value expressions of every dict literal that is a note: one with a ``*-text``, ``*-key`` or ``*-link`` key."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        keys = [key.value for key in node.keys if isinstance(key, ast.Constant) and isinstance(key.value, str)]
        if not any(key.endswith(('-text', '-key', '-link')) or key in ('open-tool', 'address') for key in keys):
            continue
        for key, value in zip(node.keys, node.values):
            yield (key.value if isinstance(key, ast.Constant) else '?'), value


def test_the_note_emitters_are_found():
    """The search finds the nodes known to publish notes, so an empty result can never pass for a clean one."""
    names = {path.parent.name + '/' + path.name for path in _emitters()}
    assert {'telegram/IEndpoint.py', 'discord/IEndpoint.py', 'webhook/IEndpoint.py'} <= names, names
    assert any(path.name == 'db_instance_base.py' for path in _emitters()), names


@pytest.mark.parametrize('path', _emitters(), ids=lambda path: f'{path.parent.name}/{path.name}')
def test_no_note_is_built_from_a_secret(path):
    """A note's value never reads a secret-holding name: not whole, not a slice, not inside an f-string."""
    tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    built_from_a_secret = [
        f'{path.name}:{value.lineno}: note key {key!r} is built from {ast.unparse(value)}'
        for key, value in _note_values(tree)
        if _names_a_secret(value)
    ]
    assert built_from_a_secret == [], built_from_a_secret
