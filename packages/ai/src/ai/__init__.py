# ------------------------------------------------------------------------------
# Main module
# ------------------------------------------------------------------------------

"""
Warning Suppression for ML Libraries.

Automatically imported by ai.common.models and model server.
Suppresses third-party warnings unless --verbose is specified.

These warnings are suppressed:
- pkg_resources deprecation (ctranslate2) - setuptools migration, not our code
- TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD info message - expected, our security bypass
- torch.distributed redirect warnings - Windows-specific, harmless
- transformers deprecation warnings - upstream, not our code
"""

import importlib.abc
import importlib.machinery
import os
import sys
import warnings
import logging
from os.path import dirname, join, realpath
from depends import depends  # type: ignore

# =========================================================================
# ENVIRONMENT VARIABLES (must be set before importing torch)
# =========================================================================

# Ensure HuggingFace shows download progress
os.environ['HF_HUB_DISABLE_PROGRESS_BARS'] = '0'

# PyTorch 2.6+ security: disable weights_only enforcement for trusted HuggingFace models
os.environ['TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD'] = '1'

# Suppress tokenizers parallelism warning
os.environ['TOKENIZERS_PARALLELISM'] = 'false'

# Disable HuggingFace Hub symlinks
os.environ['HF_HUB_DISABLE_SYMLINKS'] = '1'
os.environ['HF_HUB_DISABLE_SYMLINKS_WARNING'] = '1'

# Track if we've already run suppression
_suppressed = False


# Determine if we are in verbose mode
def _is_verbose() -> bool:
    """Check if --verbose or -v flag is present on command line."""
    return '--verbose' in sys.argv or '-v' in sys.argv


# Apply warning suppressions
def _apply_suppressions():
    """Apply all warning suppressions (called once on import)."""
    global _suppressed

    if _suppressed:
        return

    # Check for verbose mode
    if _is_verbose():
        _suppressed = True
        return  # Don't suppress anything in verbose mode

    # =========================================================================
    # PYTHON WARNINGS FILTERS
    # =========================================================================

    # --- ctranslate2 ---
    # "pkg_resources is deprecated as an API..."
    warnings.filterwarnings('ignore', message='.*pkg_resources is deprecated.*')

    # --- pytorch_lightning / lightning_fabric ---
    # "Environment variable TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD detected"
    warnings.filterwarnings('ignore', message='.*TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD.*')

    # --- torch.distributed ---
    # "NOTE: Redirects are currently not supported in Windows or MacOs"
    warnings.filterwarnings('ignore', message='.*Redirects are currently not supported.*')
    warnings.filterwarnings('ignore', category=UserWarning, module='torch.distributed')

    # --- transformers ---
    warnings.filterwarnings('ignore', message='.*is deprecated and will be removed.*', module='transformers')

    # --- faster-whisper / ctranslate2 ---
    warnings.filterwarnings('ignore', category=FutureWarning, module='faster_whisper')
    warnings.filterwarnings('ignore', category=FutureWarning, module='ctranslate2')

    # =========================================================================
    # LOGGING CONFIGURATION
    # =========================================================================

    logging.getLogger('torch.distributed.elastic').setLevel(logging.ERROR)
    logging.getLogger('torch.distributed.elastic.multiprocessing.redirects').setLevel(logging.ERROR)

    # Suppress faster-whisper verbose logging
    logging.getLogger('faster_whisper').setLevel(logging.WARNING)

    _suppressed = True


# Apply suppressions on import
_apply_suppressions()

CONST_AI_ROOT = dirname(realpath(__file__))
CONST_AI_NODE_SCRIPT = join(CONST_AI_ROOT, 'node.py')
CONST_AI_REQUIREMENTS = join(CONST_AI_ROOT, 'requirements.txt')

depends(CONST_AI_REQUIREMENTS)


def install_node_baseline() -> None:
    """Install the baseline every node assumes (numpy, requests, ...): the engine's own `requirements.txt`.

    The file ships beside the engine executable. An engine that has none (a tree
    built without it) installs nothing here.

    `node.py` calls this on the engine's run path, before the pipeline loads. It never
    runs on `import ai`: installing packages is run-path work, and the server imports a
    node's `IValidator` in CONFIG mode, which must resolve no pip. The engine run directly
    on a task file does not go through `node.py`; there a node finds the baseline only if
    it is already installed (the Docker image installs it at build time).
    """
    requirements = join(dirname(os.path.abspath(sys.executable)), 'requirements.txt')
    if os.path.exists(requirements):
        depends(requirements)


class _NodesNamespaceFinder(importlib.abc.MetaPathFinder):
    """Resolve ``nodes`` as a PEP 420 namespace package even when a leftover ``nodes/__init__.py`` exists."""

    def find_spec(self, fullname: str, path=None, target=None):
        if fullname != 'nodes' or path is not None:
            return None
        locations: list[str] = []
        seen: set[str] = set()
        for entry in sys.path:
            if not isinstance(entry, str):
                continue
            candidate = join(entry or os.getcwd(), 'nodes')
            if not os.path.isdir(candidate):
                continue
            resolved = realpath(candidate)
            key = os.path.normcase(resolved)
            if key not in seen:
                seen.add(key)
                locations.append(resolved)
        if not locations:
            return None
        spec = importlib.machinery.ModuleSpec('nodes', None, is_package=True)
        spec.submodule_search_locations = locations
        return spec


def ensure_nodes_namespace() -> bool:
    """Keep ``nodes`` a namespace package if an older install left ``nodes/__init__.py`` on ``sys.path``.

    Under PEP 420, a regular package anywhere later on ``sys.path`` shadows a namespace package earlier on
    ``sys.path`` (such as ``<env>/nodes`` or ``--nodes``). When a leftover ``nodes/__init__.*`` is found,
    log a warning and install a meta-path finder so ``nodes`` loads as a namespace package across every
    ``nodes/`` root on ``sys.path`` in order without executing the leftover file.
    """
    suffixes = tuple(importlib.machinery.SOURCE_SUFFIXES) + tuple(importlib.machinery.BYTECODE_SUFFIXES)
    shadowing: list[str] = []
    seen: set[str] = set()
    for entry in sys.path:
        if not isinstance(entry, str):
            continue
        candidate = join(entry or os.getcwd(), 'nodes')
        if not os.path.isdir(candidate):
            continue
        resolved = realpath(candidate)
        key = os.path.normcase(resolved)
        if key in seen:
            continue
        seen.add(key)
        for ext in suffixes:
            init_file = join(resolved, f'__init__{ext}')
            if os.path.isfile(init_file):
                shadowing.append(init_file)
                break
    if not shadowing:
        return False
    try:
        from engLib import warning as _warn
    except Exception:
        _warn = logging.warning
    for init_file in shadowing:
        _warn(
            f'Ignoring leftover {init_file}: nodes is a namespace package; remove this file from the runtime directory'
        )
    if not any(isinstance(f, _NodesNamespaceFinder) for f in sys.meta_path):
        sys.meta_path.insert(0, _NodesNamespaceFinder())
    return True
