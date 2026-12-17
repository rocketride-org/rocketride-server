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
File Discovery and Validation Utilities for RocketRide CLI.

This module provides utilities for discovering files from patterns, wildcards,
and directories, plus validation functions to ensure files are accessible
before processing. Use these functions to handle complex file discovery
scenarios with comprehensive validation and error reporting.

The file utilities support various input patterns including direct file paths,
wildcard patterns, and directory traversal with automatic deduplication,
accessibility testing, and detailed error reporting for problematic files.

Key Features:
    - Multi-pattern file discovery with wildcard and directory support
    - Recursive directory traversal that leaves out (and counts) hidden entries
    - Arguments that match no file reported, never dropped
    - Automatic duplicate removal while preserving order
    - File accessibility validation with detailed error reporting
    - Cross-platform path handling and file system operations

Usage:
    found = find_files(["*.txt", "data/", "specific_file.json"])
    valid_files, invalid_files = validate_files(found.files)

Components:
    find_files: Discover files from patterns and directories
    validate_files: Validate file accessibility and permissions
"""

import os
import glob
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Tuple


@dataclass
class FoundFiles:
    """
    What the file arguments of ``upload`` came to.

    Attributes:
        files: Absolute paths of every matched file, each once.
        unmatched: The arguments that name no file: no such path, and a
            pattern that matches no file.
        hidden_skipped: Hidden files and folders (names starting with ``.``)
            the folder walks left out.
        unreadable_folders: Folders the walks could not list (no permission,
            gone mid-walk) and so left out.
    """

    files: List[str] = field(default_factory=list)
    unmatched: List[str] = field(default_factory=list)
    hidden_skipped: int = 0
    unreadable_folders: int = 0


def _walk_folder(folder: Path, files: List[str], found: FoundFiles) -> None:
    """
    Collect the files under a folder, leaving out hidden entries and folders it cannot read.

    An entry whose name starts with ``.`` (a file, or a folder such as
    ``.git`` with everything in it) is counted and not entered: a hidden file
    is uploaded only when the command line names it. A folder that cannot be
    listed (a root-owned ``lost+found``) is counted and skipped, so one
    unreadable corner does not cost the upload every other file. A linked
    folder is not followed, so a link loop cannot recurse.

    Args:
        folder: The folder to walk.
        files: Receives the absolute path of every file found.
        found: Its ``hidden_skipped`` and ``unreadable_folders`` counts are raised.
    """
    # step: list the folder whole before entering anything, so a read error leaves no half-listed folder
    try:
        with os.scandir(folder) as listing:
            entries = list(listing)
    except OSError:
        found.unreadable_folders += 1
        return
    for entry in entries:
        if entry.name.startswith('.'):
            # A hidden entry is counted, never entered
            found.hidden_skipped += 1
            continue
        # step: ask what the entry is; an entry the system cannot say that about (a link that
        # leads back to itself) is left out, and the files beside it are still found
        try:
            is_folder = entry.is_dir(follow_symlinks=False)
            is_file = not is_folder and entry.is_file()
        except OSError:
            continue
        if is_folder:
            _walk_folder(Path(entry.path), files, found)
        elif is_file:
            # A file, or a link that leads to one
            files.append(str(Path(entry.path).absolute()))


def find_files(patterns: List[str]) -> FoundFiles:
    """
    Find all files matching the given patterns.

    A file is taken as named, hidden or not. A folder is walked with its
    hidden entries, and the folders it cannot read, left out and counted.
    Anything else is a glob pattern,
    which (as in a shell) matches a hidden name only when the pattern spells
    the leading dot. An argument that comes to no file at all is reported in
    ``unmatched``, so the caller can refuse it rather than drop it.

    Args:
        patterns: List of file patterns, paths, or directories to search

    Returns:
        FoundFiles: the matched files (absolute, deduplicated in order), the
        arguments that matched none, and the hidden and unreadable-folder counts.

    Pattern Types Supported:
        - Direct file paths: "path/to/file.txt"
        - Wildcard patterns: "*.txt", "data/**/*.json"
        - Directory paths: "my_directory" (recursively searches all files but hidden ones)

    Usage:
        ```python
        found = find_files(['*.log', 'data/', 'config.json'])
        if found.unmatched:
            raise SystemExit(f'No files found matching {", ".join(found.unmatched)}')
        for file_path in found.files:
            print(f'Found: {file_path}')
        ```
    """
    found = FoundFiles()
    files: List[str] = []
    for pattern in patterns:
        path = Path(pattern)
        # step: ask what the argument names; one the system cannot say that about (no permission
        # on the way to it, a link that leads back to itself) names no file and is reported so
        try:
            is_file = path.is_file()
            is_folder = not is_file and path.is_dir()
        except OSError:
            found.unmatched.append(pattern)
            continue
        if is_file:
            files.append(str(path.absolute()))
        elif is_folder:
            _walk_folder(path, files, found)
        else:
            # Not a file or folder: a glob pattern, which must match at least one file
            matched_files = [m for m in glob.glob(pattern, recursive=True) if os.path.isfile(m)]
            if not matched_files:
                found.unmatched.append(pattern)
            files.extend(str(Path(m).absolute()) for m in matched_files)

    # Remove duplicates while preserving order
    found.files = list(dict.fromkeys(files))
    return found


def validate_files(files_list: List[str]) -> Tuple[List[str], List[str]]:
    """
    Validate that all files exist and are accessible.

    Tests file accessibility by checking existence and attempting to read
    the first byte of each file to ensure permissions and availability.

    Args:
        files_list: List of file paths to validate

    Returns:
        Tuple[List[str], List[str]]: (valid_files, error_messages)

    Validation Tests:
        1. File existence check using os.path.isfile()
        2. Read accessibility test by opening and reading first byte
        3. Error categorization with descriptive messages

    Error Categories:
        - File not found: Path doesn't exist or isn't a file
        - Permission denied: File exists but cannot be read
        - Other OS errors: Disk issues, network problems, etc.

    Usage:
        ```python
        # Validate discovered files
        found = find_files(patterns)
        valid_files, errors = validate_files(found.files)

        # Handle validation results
        if errors:
            print('Validation errors:')
            for error in errors:
                print(f'  - {error}')

        # Process valid files
        for file_path in valid_files:
            # File is guaranteed to be readable
            process_file(file_path)
        ```
    """
    valid_files = []
    invalid_files = []

    for filepath in files_list:
        if os.path.isfile(filepath):
            try:
                with open(filepath, 'rb') as f:
                    f.read(1)
                valid_files.append(filepath)
            except OSError as e:
                invalid_files.append(f'Cannot read {Path(filepath).name}: {e}')
        else:
            invalid_files.append(f'File not found: {Path(filepath).name}')

    return valid_files, invalid_files
