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

# vcpkg triplet for the rocketride Linux build (clang, x64).
# NOTE: Keep this file limited to the VCPKG_* variables

set(VCPKG_TARGET_ARCHITECTURE x64)
set(VCPKG_LIBRARY_LINKAGE static)
set(VCPKG_CRT_LINKAGE dynamic)
set(VCPKG_CMAKE_SYSTEM_NAME Linux)
set(VCPKG_BUILD_TYPE release)

set(CMAKE_C_COMPILER "clang" CACHE STRING "" FORCE)
set(CMAKE_CXX_COMPILER "clang++" CACHE STRING "" FORCE)

# Fixes curl build
set(THREADS_PTHREAD_ARG "2" CACHE STRING "Fix curl" FORCE)
set(HAVE_POLL_FINE_EXITCODE "ON" CACHE STRING "Fix curl" FORCE)
set(HAVE_POLL_FINE_EXITCODE__TRYRUN_OUTPUT "" CACHE STRING "Fix curl" FORCE)

set(VCPKG_CXX_FLAGS "-stdlib=libc++")
set(VCPKG_C_FLAGS "")

# Catch2: The JVM uses POSIX signals, so Catch2 must not use them.
set(VCPKG_CXX_FLAGS "${VCPKG_CXX_FLAGS} -DCATCH_CONFIG_NO_POSIX_SIGNALS")
set(VCPKG_C_FLAGS "${VCPKG_C_FLAGS} -DCATCH_CONFIG_NO_POSIX_SIGNALS")

# Python: libengine.so, which embeds it, is loaded at program start, so the
# interpreter can read its thread state without calling __tls_get_addr.
# CFLAGS_NODIST builds only Python itself with the flag: extensions compiled
# later against this Python do not inherit it.
if ("${PORT}" STREQUAL "python3")
	set(VCPKG_MAKE_CONFIGURE_OPTIONS "CFLAGS_NODIST=-ftls-model=initial-exec")
endif()

set(VCPKG_LINKER_FLAGS "-stdlib=libc++")

# Python: the engine exports its symbols for the embedded interpreter (see the flags);
# dependencies must not.
set(VCPKG_LINKER_FLAGS "${VCPKG_LINKER_FLAGS} -Wl,--no-export-dynamic")

# Crashpad: gn links crashpad_handler with the flags from here, and ld.bfd can
# emit a DT_INIT that makes the handler crash in _init before main.
set(VCPKG_LINKER_FLAGS "${VCPKG_LINKER_FLAGS} -fuse-ld=lld")
