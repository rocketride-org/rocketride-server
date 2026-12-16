# Copyright 2026 Aparavi Software AG. MIT License.
"""Every pip install of the server's Python wheel in the docs names a file pip accepts."""

import re
from fnmatch import fnmatch
from pathlib import Path

from packaging.utils import InvalidWheelFilename, parse_wheel_filename

ROOT = Path(__file__).parents[1]
DOCS = ('docs/agents/context/ROCKETRIDE_python_API.md', 'docs/public/product/clients/index.md')
PIP_WHEEL_INSTALL = re.compile(r'^\s*pip install (\S*/client/python/\S+|\S+\.whl)\s*(?:#.*)?$', re.MULTILINE)
# A sample of the name the server gives the wheel (Content-Disposition), which curl -J saves it under
SERVED = 'rocketride-1.0.0-py3-none-any.whl'


def test_documented_pip_installs_name_a_wheel_pip_accepts():
    # pip reads a wheel's name and version from the file name, the URL's last
    # segment, before it sends any request, so the name alone decides
    documented = [
        (doc, arg) for doc in DOCS for arg in PIP_WHEEL_INSTALL.findall((ROOT / doc).read_text(encoding='utf-8'))
    ]
    assert documented
    refused = []
    for doc, arg in documented:
        name = arg.rsplit('/', 1)[-1].replace('{version}', '1.0.0')
        if '*' in name:
            if not fnmatch(SERVED, name):
                refused.append(f'{doc}: `pip install {arg}` matches no file named like {SERVED}')
                continue
            name = SERVED
        try:
            parse_wheel_filename(name)
        except InvalidWheelFilename as e:
            refused.append(f'{doc}: pip refuses `pip install {arg}`: {e}')
    assert not refused, '\n'.join(refused)
