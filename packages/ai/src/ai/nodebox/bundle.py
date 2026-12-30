"""
A node's packages as a bundle: resolved, locked with hashes and unpacked once, at publish, for the one host image.

    lock(NODE_DIR)             resolve only: the lock, or the reason for the author; downloads nothing
    build(NODE_DIR, OUT_DIR)   write the bundle folder OUT_DIR
    pack(OUT_DIR, FILE)        one archive of a bundle folder, and its sha256

A bundle folder is all a generic host needs to run one node version (host/bundled.py):

    bundle.json          what it was made for and what it holds (FORMAT)
    requirements.lock    every package the node resolved to, each with its hashes; the published version never changes
    site/                the unpacked wheels the base image does not already hold
    nodes/MODULE/        the node's own files

Only ready-made wheels are taken (``--only-binary :all:``), so no package's own code runs here: nothing is built
and nothing is imported. The resolve is made under the base image's packages, as the engine resolves a node under its
own: a node adds packages and never moves one the host has loaded. This runs in that image, so they are the ones
installed here. uv gets none of this process's environment, so no key of ours can reach an index or a package.
"""

import compileall
import fnmatch
import gzip
import hashlib
import json
import os
import py_compile
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from importlib import metadata

FORMAT = 1

#: What the generic image runs: the wheels are chosen for it, whatever machine makes the bundle
PYTHON_VERSION = '3.12'
PLATFORMS = {'amd64': 'x86_64-manylinux_2_36', 'arm64': 'aarch64-manylinux_2_36'}

#: The most a node may bring into a container of its own; one that needs more runs with the whole pipeline
MAX_PACKAGES = 150
MAX_UNPACKED_BYTES = 500 * 1024**2
MAX_FILES = 60_000
LOCK_SECONDS = 60
INSTALL_SECONDS = 300
WATCH_SECONDS = 2

#: The upload rule of ai/account/node_deploy.py: an index, a direct reference, a URL or a path
_UNSAFE_REQUIREMENT = re.compile(r'^\s*[-.~]|[/\\@]|\bfile:', re.IGNORECASE)
_PIN = re.compile(r'^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\;]+)')


class BundleError(RuntimeError):
    """Why a node's packages cannot be bundled, in words for the node's author."""


class TooLarge(BundleError):
    """The packages are over what a container of one node holds. The node may still run with the whole pipeline."""


def _name(name):
    return re.sub(r'[-_.]+', '-', name).lower()


def _uv():
    beside = os.path.dirname(sys.executable)  # an engine has it in bin/
    for path in (shutil.which('uv'), os.path.join(beside, 'uv'), os.path.join(beside, 'bin', 'uv')):
        if path and os.path.isfile(path):
            return path
    raise RuntimeError('uv was not found')


def _run(args, seconds, what, cache):
    """
    Uv with an environment of its own: a place for its cache and nothing else of ours.

    The cache holds every package unpacked, so its size is watched while uv works: a set of several GB ends here
    and not when the disk is full.
    """
    env = {name: os.environ[name] for name in ('PATH', 'HOME', 'TMPDIR', 'SSL_CERT_FILE') if name in os.environ}
    env['UV_CACHE_DIR'] = cache
    end = time.monotonic() + seconds
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        with subprocess.Popen([_uv(), *args, '--no-config'], env=env, stdout=out, stderr=err) as uv:
            try:
                while True:
                    try:
                        uv.wait(WATCH_SECONDS)
                        break
                    except subprocess.TimeoutExpired:
                        pass
                    if _measure(cache)[1] > MAX_UNPACKED_BYTES * 1.1:  # the cache holds the index's answers too
                        raise TooLarge(f'requirements.txt: the packages are over {_mb(MAX_UNPACKED_BYTES)} MB')
                    if time.monotonic() > end:
                        raise BundleError(
                            f'requirements.txt: {what} took over {seconds} seconds. Try again, or ask for fewer packages'
                        )
            except BaseException:
                uv.kill()
                raise
        said = []
        for file in (out, err):
            file.seek(0)
            said.append(file.read().decode('utf-8', 'replace'))
    if 'No space left on device' in said[1]:
        raise TooLarge('requirements.txt: the packages do not fit the disk they are prepared on')
    if uv.returncode < 0:  # the kernel ended it: over the memory of the container it runs in
        raise TooLarge('requirements.txt: the packages need more memory than there is where they are prepared')
    return subprocess.CompletedProcess(args, uv.returncode, *said)


def _mb(size):
    return f'{size / 1024**2:.0f}'


def _target(arch, uv_args):
    args = ['--python', sys.executable, '--python-version', PYTHON_VERSION, '--python-platform', PLATFORMS[arch]]
    return [*args, '--only-binary', ':all:', *uv_args]


def _reason(text, base, arch):
    """Uv's refusal in the author's words."""
    said = ' '.join(re.sub(r'[×╰─▶]', ' ', text).split())
    if re.search(r'Failed to fetch|error sending request|Request failed after', said):
        return 'the package index could not be reached. Try again in a few minutes'
    where = f'Linux {"x86-64" if arch == "amd64" else "ARM"} on Python {PYTHON_VERSION}'
    found = re.search(
        r'(?:all versions of|there are no versions of) (\S+?)(?:[<>=!~]\S*)? (?:have|has) no usable wheels', said
    )
    found = found or re.search(r'(\S+?)(?:[<>=!~]=?\S*)? has no (?:usable wheels|wheels with a matching)', said)
    if found:
        return (
            f"{found.group(1)} has no ready-made build (wheel) for {where}, and a node's packages are never built "
            'from source. Use a version or a package that publishes one'
        )
    found = re.search(r'(\S+) was not found in the package registry', said)
    if found:
        return f'{found.group(1)} is not a package on PyPI, the only index a node may use'
    found = re.search(r'there is no version of (\S+?)==(\S+)', said)
    if found:
        return f'{found.group(1)} has no version {found.group(2)} on PyPI'
    for one, two in re.findall(r'you require (\S+) and (\S+)', said):
        name = _name(_PIN.match(one).group(1)) if _PIN.match(one) else _name(re.split(r'[<>=!~]', one)[0])
        if name in base and name == _name(re.split(r'[<>=!~]', two)[0]):
            return _moved(name, base, one if base[name] not in one else two)
    return said.replace('No solution found when resolving dependencies: ', '')[:600]


def _moved(name, base, asked):
    return (
        f"{name} is part of every node's container at version {base[name]}, and a node cannot change it "
        f'(asked: {asked}). Remove the version, or use {name}=={base[name]}'
    )


def read_base(path=None):
    """The base image's packages, name to version: the ones installed here, or those of a ``pip freeze``."""
    if path is None:
        return {_name(found.name): found.version for found in metadata.distributions() if found.name}
    with open(path, encoding='utf-8') as file:
        return {_name(pin.group(1)): pin.group(2) for pin in map(_PIN.match, file) if pin}


def _requirement_files(node_dir):
    """The node's requirement files and its overrides, the ones the engine installs for it (rocketlib's ``depends``)."""
    names = sorted(os.listdir(node_dir)) if os.path.isdir(node_dir) else []
    wanted = [os.path.join(node_dir, name) for name in names if fnmatch.fnmatchcase(name, 'requirement*.txt')]
    return wanted, [os.path.join(node_dir, name) for name in names if name == 'overrides.txt']


def lock(node_dir, base_path=None, arch='amd64', uv_args=(), cache=None):
    """
    Resolve a node's requirements for the generic image, without downloading a package.

    Args:
        node_dir: The node's folder; it may have no requirement file.
        base_path: The base image's ``pip freeze``; the packages installed here when None. Their versions are fixed.
        arch: amd64 or arm64.
        uv_args: More arguments for uv (the tests name a folder of wheels in place of PyPI).
        cache: The folder of uv's cache; one for this call when None.

    Returns:
        The lock's text, and its blocks by package: ``{name: (version, block)}``.

    Raises:
        TooLarge: More packages than a node may bring.
        BundleError: A line is no package name, or the packages cannot be installed; the message is for the author.
    """
    base = read_base(base_path)
    wanted, overrides = _requirement_files(node_dir)
    if not wanted:
        return '', {}
    for path in (*wanted, *overrides):
        with open(path, encoding='utf-8-sig') as file:
            for line in file:
                if _UNSAFE_REQUIREMENT.search(line.split('#', 1)[0]):
                    raise BundleError(f'{os.path.basename(path)}: {line.strip()!r} is not a package name')
    with tempfile.TemporaryDirectory() as folder:
        fixed = os.path.join(folder, 'base.txt')
        with open(fixed, 'w', encoding='utf-8') as file:
            file.writelines(f'{name}=={version}\n' for name, version in sorted(base.items()))
        args = ['pip', 'compile', *wanted, '-c', fixed, *(arg for path in overrides for arg in ('--override', path))]
        args += [*_target(arch, uv_args), '--generate-hashes', '--no-header', '--no-annotate', '-q']
        done = _run(args, LOCK_SECONDS, 'choosing versions', cache or os.path.join(folder, 'cache'))
    if done.returncode:
        raise BundleError(f'requirements.txt: {_reason(done.stderr, base, arch)}')
    blocks, name = {}, None
    for line in done.stdout.splitlines(keepends=True):
        pin = _PIN.match(line)
        if pin:
            name = _name(pin.group(1))
            blocks[name] = (pin.group(2), line)
        elif name and line[:1].isspace():
            blocks[name] = (blocks[name][0], blocks[name][1] + line)
    for name, (version, _) in blocks.items():  # an override wins over the fixed versions, so it is looked at here
        if base.get(name, version) != version:
            raise BundleError(f'overrides.txt: {_moved(name, base, f"{name}=={version}")}')
    if len(blocks) > MAX_PACKAGES:
        raise TooLarge(f'requirements.txt: {len(blocks)} packages in all, and a node may bring {MAX_PACKAGES}')
    return done.stdout, blocks


def _measure(folder):
    count = size = 0
    for root, _, names in os.walk(folder):
        for name in names:
            count += 1
            try:
                size += os.lstat(os.path.join(root, name)).st_size
            except FileNotFoundError:  # uv moves files while it works
                pass
    return count, size


def _pure(site):
    """Whether no wheel in the folder holds compiled code, so the bundle runs on any machine."""
    for entry in os.listdir(site):
        wheel = os.path.join(site, entry, 'WHEEL')
        if entry.endswith('.dist-info') and os.path.exists(wheel):
            with open(wheel, encoding='utf-8') as file:
                if any(line.startswith('Tag:') and not line.strip().endswith('-none-any') for line in file):
                    return False
    return True


def build(node_dir, out_dir, module=None, base_path=None, arch='amd64', uv_args=()):
    """
    Write the bundle folder of one node version.

    Args:
        node_dir: The node's folder.
        out_dir: The bundle folder to write; replaced when it exists, absent after a failure.
        module: The folder name the host imports the node under; the node folder's own name when None.
        base_path: As in ``lock``.
        arch: amd64 or arm64.
        uv_args: More arguments for uv.

    Returns:
        The manifest written to ``bundle.json``.

    Raises:
        TooLarge: The packages are over a limit.
        BundleError: As ``lock``.
    """
    started = time.monotonic()
    node_dir = os.path.abspath(node_dir)
    module = module or os.path.basename(node_dir)
    base = read_base(base_path)
    shutil.rmtree(out_dir, ignore_errors=True)
    site, cache = os.path.join(out_dir, 'site'), f'{os.path.abspath(out_dir)}.cache'
    os.makedirs(site)
    try:
        text, blocks = lock(node_dir, base_path, arch, uv_args, cache)
        own = {name: found for name, found in blocks.items() if name not in base}
        with open(os.path.join(out_dir, 'requirements.lock'), 'w', encoding='utf-8') as file:
            file.write(text)
        if own:
            wanted = os.path.join(out_dir, 'own.lock')
            with open(wanted, 'w', encoding='utf-8') as file:
                file.writelines(block for _, block in own.values())
            # The hashes of the lock are checked against what is downloaded; --no-deps: the lock is the whole answer
            args = ['pip', 'install', '--target', site, '-r', wanted, '--require-hashes', '--no-deps']
            args += ['--link-mode', 'hardlink', '--no-compile', '-q', *_target(arch, uv_args)]
            done = _run(args, INSTALL_SECONDS, 'the download', cache)
            os.remove(wanted)
            if done.returncode:
                raise BundleError(f'requirements.txt: {_reason(done.stderr, base, arch)}')
        shutil.rmtree(cache, ignore_errors=True)
        shutil.rmtree(os.path.join(site, 'bin'), ignore_errors=True)  # commands: their first line names this machine
        # Compiled here when this is the image's Python, so a start compiles nothing. Compiling runs none of the code;
        # the files are read without a look at the source's date, which an archive does not keep
        compiled = PYTHON_VERSION == '%d.%d' % sys.version_info[:2]
        if compiled:
            compileall.compile_dir(site, quiet=2, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        files, size = _measure(site)
        if size > MAX_UNPACKED_BYTES or files > MAX_FILES:
            raise TooLarge(
                f'requirements.txt: the packages unpack to {_mb(size)} MB in {files} files, and a node may bring '
                f'{_mb(MAX_UNPACKED_BYTES)} MB in {MAX_FILES} files'
            )
        shutil.copytree(node_dir, os.path.join(out_dir, 'nodes', module), ignore=shutil.ignore_patterns('__pycache__'))
        manifest = {
            'format': FORMAT,
            'module': f'nodes.{module}',
            'python': PYTHON_VERSION,
            'platform': 'any' if _pure(site) else PLATFORMS[arch],
            'packages': sorted(f'{name}=={found[0]}' for name, found in own.items()),
            # What the lock takes from the base image: a host whose image has another version refuses the bundle
            'base': {name: found[0] for name, found in sorted(blocks.items()) if name not in own},
            'compiled': compiled,
            'files': files,
            'bytes': size,
            'seconds': round(time.monotonic() - started, 1),
        }
        with open(os.path.join(out_dir, 'bundle.json'), 'w', encoding='utf-8') as file:
            json.dump(manifest, file, indent=1)
        return manifest
    except BaseException:
        shutil.rmtree(out_dir, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(cache, ignore_errors=True)


def pack(out_dir, archive):
    """One gzip archive of a bundle folder, the same bytes for the same folder. Returns its sha256."""

    def plain(member):
        member.uid = member.gid = member.mtime = 0
        member.uname = member.gname = ''
        return member

    # mtime=0 and no name: gzip's own header would otherwise differ on every run
    with open(archive, 'wb') as file, gzip.GzipFile('', 'wb', compresslevel=6, mtime=0, fileobj=file) as raw:
        with tarfile.open(fileobj=raw, mode='w') as tar:
            for name in sorted(os.listdir(out_dir)):
                tar.add(os.path.join(out_dir, name), arcname=name, filter=plain)
    digest = hashlib.sha256()
    with open(archive, 'rb') as file:
        for piece in iter(lambda: file.read(1 << 20), b''):
            digest.update(piece)
    return digest.hexdigest()
