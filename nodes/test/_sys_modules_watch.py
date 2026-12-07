# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
The sys.modules guard of the node tests: what it watches and the leaks still left for their owners.

The rules are packages/ai/tests/_sys_modules_guard.py's, loaded from that file
by path (this tree is not a package of that one), and tested there; this file
names the node tests' watched packages and expected leaks, and conftest.py
registers the guard (``GUARD``) for the tests under nodes/test.

numpy, depends and engLib are not watched here: _sys_modules_guard.py of this
directory pins them (imported once, the same object for the whole session) and
checks them after every test, so the two guards never judge the same name.
"""

import importlib.util
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_RULES_FILE = _HERE.parents[1] / 'packages' / 'ai' / 'tests' / '_sys_modules_guard.py'


def _load_rules():
    """The shared guard module, loaded from its file under a name of its own (its state lives in each instance)."""
    spec = importlib.util.spec_from_file_location('rocketride_nodes_sys_modules_rules', _RULES_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rules = _load_rules()

#: The names the older guard of this directory pins (_sys_modules_guard._PINNED_MODULES): judged there only
_PINNED_ELSEWHERE = frozenset({'numpy', 'depends', 'engLib'})

#: The third-party packages the node tests stand in for
_NODE_SDKS = frozenset(
    {
        'PIL',
        'aiohttp',
        'arango',
        'chromadb',
        'cohere',
        'discord',
        'elasticsearch',
        'filetype',
        'google',
        'google_auth_httplib2',
        'grpc',
        'httplib2',
        'img2table',
        'json5',
        'landingai_ade',
        'langchain',
        'langchain_anthropic',
        'langchain_aws',
        'langchain_openai',
        'langchain_text_splitters',
        'llama_cloud_services',
        'llama_parse',
        'mistralai',
        'msal',
        'neo4j',
        'openai',
        'opensearchpy',
        'pinecone',
        'psycopg2',
        'pygit2',
        'pymilvus',
        'qdrant_client',
        'rank_bm25',
        'redis',
        'sounddevice',
        'tenacity',
        'tiktoken',
        'weaviate',
    }
)

#: The node packages, by the top-level names the node tests import them under
_NODE_PACKAGES = frozenset(
    entry.name
    for entry in (_HERE.parent / 'src' / 'nodes').iterdir()
    if entry.is_dir() and not entry.name.startswith(('_', '.'))
)

#: The top-level names whose modules are watched: the engine's own packages and the SDKs the packages/ai tests
#: stand in for, the node SDKs and the node packages, less the pinned names
WATCHED = (rules.WATCHED | _NODE_SDKS | _NODE_PACKAGES) - _PINNED_ELSEWHERE

#: Leaks left for their owners: (test node id prefix, exact module name) -> why it is still expected
EXPECTED = {
    ('test/test_rocketride_db.py::TestAccountStub', 'ai.account.base'): (
        'account_cls records ai.account.base after loading it, so monkeypatch puts back the copy; the fix records '
        'the name first'
    ),
    ('test/test_rocketride_db.py::TestAccountStub', 'ai.account.oss'): (
        'account_cls records ai.account.oss after loading it, so monkeypatch puts back the copy; the fix records '
        'the name first'
    ),
}

#: The node tests' guard: registered by conftest.py
GUARD = rules.SysModulesGuard(
    watched=WATCHED,
    expected=EXPECTED,
    option='nodes-sys-modules-guard',
    source='packages/ai/tests/_sys_modules_guard.py, watched names in nodes/test/_sys_modules_watch.py',
    root=_HERE,
)
