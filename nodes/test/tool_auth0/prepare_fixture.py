"""Refresh Auth0 and SDK in an explicitly designated disposable build runtime."""

import argparse
import importlib.util
import json
import shutil
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runtime', type=Path, help='Existing disposable runtime under build/auth0-*')
    args = parser.parse_args()
    runtime = args.runtime.resolve()
    build = (ROOT / 'build').resolve()
    if runtime.parent != build or not runtime.name.startswith('auth0-'):
        parser.error('Runtime must be an existing build/auth0-* directory')
    server = runtime / 'server'
    index_path = server / 'nodes' / 'index.json'
    if not (server / 'engine.exe').is_file() or not index_path.is_file():
        parser.error('Runtime must contain server/engine.exe and server/nodes/index.json')
    package = runtime / 'auth0-fixture-package'
    subprocess.run(['node', str(Path(__file__).with_name('package_fixture.cjs')), str(package)], check=True, cwd=ROOT)
    entry = json.loads((package / 'entry.json').read_text(encoding='utf-8'))
    index = json.loads(index_path.read_text(encoding='utf-8'))
    archive_name = index['archive']
    if Path(archive_name).name != archive_name:
        raise ValueError('Unexpected archive name')
    source = ROOT / 'dist' / 'nodes' / archive_name
    destination = runtime / 'nodes' / archive_name
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix('.auth0-tmp')
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(package / 'tool_auth0.rrnode') as replacement:
        with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as output:
            for item in original.infolist():
                if not item.filename.startswith('tool_auth0/'):
                    output.writestr(item, original.read(item))
            for item in replacement.infolist():
                output.writestr(item, replacement.read(item))
    temporary.replace(destination)
    index['nodes']['tool_auth0'] = entry
    index_path.write_text(json.dumps(index), encoding='utf-8')
    spec = importlib.util.spec_from_file_location('node_packages', ROOT / 'packages/ai/src/ai/common/node_packages.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    installed = module.unpack(
        'tool_auth0', (package / 'tool_auth0.rrnode').read_bytes(), entry['sha256'], str(index_path.parent)
    )
    if module.digest_of(installed) != entry['sha256']:
        raise RuntimeError('Installed package digest mismatch')
    shutil.copytree(
        ROOT / 'packages/client-python/src/rocketride',
        server / 'rocketride',
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'),
    )
    print('Installed digest-verified Auth0 package and staged current SDK in disposable runtime.')


if __name__ == '__main__':
    main()
