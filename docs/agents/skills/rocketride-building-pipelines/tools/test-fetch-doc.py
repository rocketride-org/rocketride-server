#!/usr/bin/env python3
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
"""Offline tests for fetch-doc.py resolution (plain python, no dependencies, no network).

Run:  python3 test-fetch-doc.py
Uses the bundled doc map (ROCKETRIDE_DOC_MAP.md). When a built site exists (dist/docs, from
`node scripts/build.js docs:build` at the repo root), it also checks that every resolved
path has a built .md page.
"""

import importlib.util
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location('fetch_doc', os.path.join(HERE, 'fetch-doc.py'))
fd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fd)

links, map_path = fd.load_map()
assert links, 'doc map not found'

# (argument, expected path). Exact node names, exact paths with and without a trailing
# slash, .md or host, and extensionless paths must resolve to the one matching page.
CASES = [
    ('llm_openai', '/nodes/llm_openai.md'),
    ('agent_rocketride', '/nodes/agent_rocketride.md'),
    ('webhook', '/nodes/webhook.md'),
    ('/nodes/llm_openai.md', '/nodes/llm_openai.md'),
    ('/nodes/llm_openai', '/nodes/llm_openai.md'),
    ('/nodes/llm_openai/', '/nodes/llm_openai.md'),
    ('nodes/llm_openai', '/nodes/llm_openai.md'),
    ('/nodes/webhook/webhook', '/nodes/webhook/webhook.md'),
    ('/nodes/webhook/webhook/', '/nodes/webhook/webhook.md'),
    ('/concepts/pipelines', '/concepts/pipelines.md'),
    ('/concepts/pipelines/', '/concepts/pipelines.md'),
    ('concepts/pipelines.md', '/concepts/pipelines.md'),
    ('https://docs.rocketride.ai/quickstart/', '/quickstart.md'),
    ('https://docs.rocketride.ai/nodes/llm_openai.md', '/nodes/llm_openai.md'),
    ('/quickstart', '/quickstart.md'),
    ('LLM_OPENAI', '/nodes/llm_openai.md'),
]

failures = 0
dist = os.path.normpath(os.path.join(HERE, *(['..'] * 5), 'dist', 'docs'))
for arg, want in CASES:
    res = fd.resolve(arg, links)
    got = res[1] if isinstance(res, tuple) else res
    ok = got == want
    if ok and os.path.isdir(dist) and not os.path.isfile(os.path.join(dist, want.lstrip('/'))):
        ok, got = False, f'{want} (not built in dist/docs)'
    print(('PASS' if ok else 'FAIL'), repr(arg), '->', got)
    failures += not ok

# Fuzzy topics still work and a nonsense query still fails cleanly.
res = fd.resolve('error handling', links)
ok = res is not None
print(('PASS' if ok else 'FAIL'), "'error handling' -> topic match", res if not isinstance(res, list) else 'candidates')
failures += not ok
ok = fd.resolve('zzzqqq', links) is None
print(('PASS' if ok else 'FAIL'), "'zzzqqq' -> no match")
failures += not ok

# CLI unchanged: --list prints "<path>   (<title>)" for an exact name.
out = subprocess.run(
    [sys.executable, os.path.join(HERE, 'fetch-doc.py'), '--list', 'llm_openai'], capture_output=True, text=True
).stdout.strip()
ok = out.startswith('/nodes/llm_openai.md')
print(('PASS' if ok else 'FAIL'), 'CLI --list llm_openai ->', out)
failures += not ok

print(f'\n{len(CASES) + 3 - failures} passed, {failures} failed')
sys.exit(1 if failures else 0)
