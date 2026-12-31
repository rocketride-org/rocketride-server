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

# vcpkg triplet of the Linux build whose libraries have AddressSanitizer
# (--cmake-config=SanitizeFull): the regular triplet plus the ASan flags.

include("${CMAKE_CURRENT_LIST_DIR}/x64-linux-clang-rocketride.cmake")

# vcpkg hashes this file into the package keys, not what it includes
set(VCPKG_HASH_ADDITIONAL_FILES "${CMAKE_CURRENT_LIST_DIR}/x64-linux-clang-rocketride.cmake")

# Recover: with halt_on_error=0 a report in a library does not end the engine.
# Line tables only: file and line in the reports, without full debug info
set(VCPKG_C_FLAGS "${VCPKG_C_FLAGS} -fsanitize=address -fsanitize-recover=address -fno-omit-frame-pointer -gline-tables-only")
set(VCPKG_CXX_FLAGS "${VCPKG_CXX_FLAGS} -fsanitize=address -fsanitize-recover=address -fno-omit-frame-pointer -gline-tables-only")
set(VCPKG_LINKER_FLAGS "${VCPKG_LINKER_FLAGS} -fsanitize=address")

# Ports run programs they have just built (configure checks, code generators,
# Python itself); their leaks at exit are not errors of the build. The options of
# the caller do not apply to them: the log_path in UBSAN_OPTIONS, which ASan reads
# too, would put a port's report among those of the engine
set(ENV{ASAN_OPTIONS} "detect_leaks=0")
set(ENV{UBSAN_OPTIONS} "")
