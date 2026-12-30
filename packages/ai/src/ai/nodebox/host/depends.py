"""The host's ``depends``: packages come with the node's bundle or the image, so this only checks and never installs."""

import os
import re
import sys
from importlib import metadata

_NODES = os.sep + 'nodes' + os.sep
_done = set()


def _missing(path):
    """The requirements of a file (and of those it includes) whose package is not installed."""
    found = []
    with open(path, encoding='utf-8') as file:
        for line in file:
            line = re.sub(r'(^|\s)#.*$', '', line).strip()
            include = re.match(r'(?:-r|--requirement)[\s=]*(\S+)', line)
            if include:
                found += _missing(os.path.join(os.path.dirname(path), include.group(1)))
                continue
            name = re.match(r'[A-Za-z0-9][A-Za-z0-9._-]*', line)
            if not name or ';' in line:  # an option, or a package only some platforms need
                continue
            try:
                metadata.version(name.group(0))
            except metadata.PackageNotFoundError:
                found.append(line)
    return found


def depends(requirements=None, shared=False):
    """Check a requirements file. A node's own missing package is an error; a platform one fails where it is imported."""
    if not requirements:
        return
    path = os.path.abspath(requirements)
    if path in _done or not os.path.exists(path):
        return
    _done.add(path)
    missing = _missing(path)
    if missing and _NODES in path:
        raise RuntimeError(f"not in the node's bundle: {', '.join(missing)}. Publish the node again")
    if missing:
        print(f'depends: not in the node image: {", ".join(missing)} ({path})', file=sys.stderr)


def load_depends(current_file, requirements_file='requirements.txt'):
    """Check the requirements file beside a module."""
    depends(os.path.join(os.path.dirname(os.path.realpath(current_file)), requirements_file))
