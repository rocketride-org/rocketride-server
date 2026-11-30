# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================
"""
OpenCV wrapper that ensures opencv-contrib-python is installed.

This is the most complete OpenCV variant, providing:
- GUI support (highgui)
- All contrib modules like ximgproc (needed by img2table for niBlackThreshold)
- numpy 2.x ABI compatibility (when >=4.13)

Usage:
    from ai.common.opencv import cv2

    # Now use cv2 as normal
    image = cv2.imread('image.png')

Import this BEFORE modules that use opencv internally (img2table, easyocr, etc.)
to ensure the correct version is installed first.

IMPORTANT: All four opencv PyPI packages (opencv-python, opencv-python-headless,
opencv-contrib-python, opencv-contrib-python-headless) share the same cv2 namespace.
Only one can be active at a time: whichever was installed last owns the cv2
folder, while every one keeps its own install record, so the installer can
report the contrib pin satisfied while a plain build's files are the ones in
place. This module therefore checks the imported cv2 itself and refuses one that
lacks the contrib function OCR table extraction calls, naming the command that
reinstalls the contrib build over it.
"""

import importlib
import os
import re
import sys

from depends import depends

# Install the modules that are subsets
requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements_1.txt'
depends(requirements)

# Now, install the full module which contains everything
requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements_2.txt'
depends(requirements)

# Import cv2
import cv2

# ==== Verification ===========================================================

#: The opencv wheel each ``(contrib, headless)`` pair of ``cv2/version.py`` flags belongs to.
_BUILDS = {
    (False, False): 'opencv-python',
    (False, True): 'opencv-python-headless',
    (True, False): 'opencv-contrib-python',
    (True, True): 'opencv-contrib-python-headless',
}


def _pinned_requirement(path: str) -> str:
    """
    The first requirement a requirements file names, comments and blank lines skipped.

    Args:
        path: The requirements file.

    Returns:
        The requirement as written (``name==version``), or '' when the file names none.
    """
    # The pin lives in the requirements file alone, so the repair command can never name another version
    with open(path, encoding='utf-8') as f:
        for line in f:
            text = line.split('#', 1)[0].strip()
            if text:
                return text
    return ''


def _owning_build(module) -> str:
    """
    Name the opencv wheel whose files the cv2 folder holds, from the flags in its ``version`` module.

    Args:
        module: The imported cv2.

    Returns:
        The wheel's name and OpenCV version, or a phrase saying the build cannot be told.
    """
    # 1. The version module: an attribute when something imported it, else the file beside the loader
    version = getattr(module, 'version', None)
    if version is None:
        try:
            version = importlib.import_module(f'{module.__name__}.version')
        except ImportError:
            return 'a build whose cv2/version.py cannot be read'

    # 2. Its contrib and headless flags name the wheel that wrote it
    flags = (bool(getattr(version, 'contrib', False)), bool(getattr(version, 'headless', False)))
    return f'{_BUILDS[flags]} {getattr(version, "opencv_version", "")}'.strip()


def _verify(module, requirement: str) -> None:
    """
    Refuse a cv2 that lacks the contrib function the OCR node's table extraction calls.

    img2table, the OCR node's table detector, binarizes every page with
    ``cv2.ximgproc.niBlackThreshold``, which only the two contrib wheels
    compile in. The function is what is checked, not the ``ximgproc`` name: a
    plain build that overwrote a contrib one leaves the contrib typing-stub
    folders behind, and cv2's loader imports such a folder as an empty
    ``cv2.ximgproc``.

    Args:
        module: The imported cv2.
        requirement: The contrib pin (``name==version``) the repair command reinstalls.

    Raises:
        ImportError: The function is missing; the message names the build that owns
            cv2, why it will not do, and the command that reinstalls the contrib build.
    """
    # 1. The function OCR table extraction calls: present means a contrib build owns cv2
    if callable(getattr(getattr(module, 'ximgproc', None), 'niBlackThreshold', None)):
        return

    # 2. The repair: reinstall the pinned contrib wheel over the folder through the
    #    engine's own depends.py, which runs uv under the engine's install lock and
    #    constraints; the package name is the pin's, up to its version specifier
    package = re.split(r'[\s<>=!~;\[]', requirement, maxsplit=1)[0]
    depends_file = getattr(sys.modules.get('depends'), '__file__', None) or 'depends.py'
    command = f'"{sys.executable}" "{depends_file}" install --reinstall-package {package} "{requirement}"'

    # 3. Refuse the import: what owns cv2, what is needed and why, and how to put it right.
    #    The native module is loaded in this process (and its files are locked on
    #    Windows), so the reinstall has to run with every engine stopped
    raise ImportError(
        f'ai.common.opencv: the cv2 at {getattr(module, "__file__", "?")} is {_owning_build(module)}, '
        'which has no cv2.ximgproc.niBlackThreshold; OCR table extraction (img2table) calls it, and only '
        'a contrib build provides it. The opencv wheels share one cv2 folder and the last one installed '
        f'owns it. Stop every engine, run: {command}, then start the engine again.'
    )


# The import fails here, with the repair, rather than on the first page OCR extracts tables from;
# the pin is requirements_2.txt's, the contrib wheel this module installs last
_verify(cv2, _pinned_requirement(requirements))

__all__ = ['cv2']
