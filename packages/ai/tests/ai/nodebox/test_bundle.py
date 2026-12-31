"""
A node's bundle: uv resolves from a folder of wheels made here, without a network.

uv is the engine's own (``bin/uv``); without one the tests that need it are skipped.
"""

import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

from ai.nodebox import bundle

HOST = os.path.join(os.path.dirname(os.path.realpath(bundle.__file__)), 'host')


def _wheel(folder, name, body, version='1.0'):
    info = f'{name}-{version}.dist-info'
    with zipfile.ZipFile(os.path.join(folder, f'{name}-{version}-py3-none-any.whl'), 'w') as wheel:
        wheel.writestr(f'{name}/__init__.py', body)
        wheel.writestr(f'{info}/METADATA', f'Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n')
        wheel.writestr(
            f'{info}/WHEEL', 'Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n'
        )
        wheel.writestr(f'{info}/RECORD', '')


def _sdist(folder, name, marker):
    """A source package whose build would write ``marker``."""
    files = {
        'setup.py': f'open({marker!r}, "w").close()\nfrom setuptools import setup\nsetup(name={name!r}, version="1.0")\n',
        'PKG-INFO': f'Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n',
    }
    with tarfile.open(os.path.join(folder, f'{name}-1.0.tar.gz'), 'w:gz') as tar:
        for path, text in files.items():
            member = tarfile.TarInfo(f'{name}-1.0/{path}')
            member.size = len(text.encode())
            tar.addfile(member, io.BytesIO(text.encode()))


class Bundle(unittest.TestCase):
    def setUp(self):
        try:
            bundle._uv()
        except RuntimeError as absent:
            raise unittest.SkipTest(str(absent)) from None
        # The wheels here are pure, and the host below is this Python
        kept, bundle.PYTHON_VERSION = bundle.PYTHON_VERSION, '%d.%d' % sys.version_info[:2]
        self.addCleanup(setattr, bundle, 'PYTHON_VERSION', kept)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.wheels = os.path.join(self.tmp.name, 'wheels')
        self.node = os.path.join(self.tmp.name, 'acme__demo')
        self.base = os.path.join(self.tmp.name, 'base.txt')
        os.makedirs(self.wheels)
        os.makedirs(self.node)
        open(self.base, 'w').close()
        self.uv_args = ('--no-index', '--find-links', self.wheels)

    def _node(self, requirements):
        with open(os.path.join(self.node, 'requirements.txt'), 'w') as file:
            file.write(requirements)
        with open(os.path.join(self.node, 'IInstance.py'), 'w') as file:
            file.write('import rrdemo\n\nVALUE = rrdemo.VALUE\n')

    def _build(self):
        out = os.path.join(self.tmp.name, 'out')
        return out, bundle.build(self.node, out, base_path=self.base, uv_args=self.uv_args)

    def _host(self, folder):
        """What a fresh host process makes of the bundle folder."""
        code = (
            f'import sys; sys.path.insert(0, {HOST!r}); import bundled, importlib; '
            'print(importlib.import_module(bundled.attach(sys.argv[1]) + ".IInstance").VALUE)'
        )
        return subprocess.run([sys.executable, '-c', code, folder], capture_output=True, text=True)

    def test_a_host_runs_the_node_from_its_packed_bundle(self):
        _wheel(self.wheels, 'rrdemo', 'VALUE = 7\n')
        self._node('rrdemo\n')
        out, manifest = self._build()
        self.assertEqual((manifest['packages'], manifest['platform']), (['rrdemo==1.0'], 'any'))
        with open(os.path.join(out, 'requirements.lock')) as file:
            self.assertRegex(file.read(), r'rrdemo==1\.0 \\\n\s+--hash=sha256:[0-9a-f]{64}')
        # Through the archive, as a ready container gets it
        archive, folder = os.path.join(self.tmp.name, 'b.tgz'), os.path.join(self.tmp.name, 'got')
        self.assertEqual(bundle.pack(out, archive), bundle.pack(out, archive + '2'))
        from ai.nodebox.host import bundled

        bundled.unpack(archive, folder)
        done = self._host(folder)
        self.assertEqual(done.stdout.strip(), '7', done.stderr)
        # The same bundle on a base image that has moved is refused, by name
        with open(os.path.join(folder, 'bundle.json')) as file:
            changed = {**json.load(file), 'base': {'rrgone': '2.0'}}
        with open(os.path.join(folder, 'bundle.json'), 'w') as file:
            json.dump(changed, file)
        self.assertIn('base image with rrgone 2.0, this one has None', self._host(folder).stderr)

    def test_a_package_without_a_wheel_is_refused_and_its_code_never_runs(self):
        marker = os.path.join(self.tmp.name, 'setup-ran')
        _sdist(self.wheels, 'rrsrc', marker)
        self._node('rrsrc\n')
        with self.assertRaises(bundle.BundleError) as refused:
            self._build()
        self.assertIn('rrsrc has no ready-made build (wheel) for Linux x86-64', str(refused.exception))
        self.assertFalse(os.path.exists(marker))
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, 'out')))

    def test_packages_over_the_size_limit_are_refused(self):
        _wheel(self.wheels, 'rrdemo', 'VALUE = 7\n' + '#' * 4096)
        self._node('rrdemo\n')
        kept, bundle.MAX_UNPACKED_BYTES = bundle.MAX_UNPACKED_BYTES, 1024
        self.addCleanup(setattr, bundle, 'MAX_UNPACKED_BYTES', kept)
        with self.assertRaises(bundle.TooLarge) as refused:
            self._build()
        self.assertIn('a node may bring', str(refused.exception))
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, 'out')))

    def test_every_requirement_file_counts_and_an_override_cannot_move_a_package_of_the_image(self):
        _wheel(self.wheels, 'rrdemo', 'VALUE = 7\n')
        _wheel(self.wheels, 'rrbase', '', '2.0')
        self._node('')
        with open(os.path.join(self.node, 'requirements_more.txt'), 'w') as file:
            file.write('rrdemo\nrrbase\n')
        self.assertEqual(self._build()[1]['packages'], ['rrbase==2.0', 'rrdemo==1.0'])
        with open(self.base, 'w') as file:
            file.write('rrbase==1.0\n')
        with open(os.path.join(self.node, 'overrides.txt'), 'w') as file:
            file.write('rrbase==2.0\n')
        with self.assertRaises(bundle.BundleError) as refused:
            self._build()
        self.assertIn("rrbase is part of every node's container at version 1.0", str(refused.exception))
