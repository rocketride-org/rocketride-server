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

# Engine compiler/linker flags for the x64-linux-clang-rocketride build (clang).

set(CMAKE_C_COMPILER "clang" CACHE STRING "" FORCE)
set(CMAKE_CXX_COMPILER "clang++" CACHE STRING "" FORCE)

# debug - full symbols, embedded
# release - symbols, optimized
# note - we do not specify DEBUG in our debug flags for linux due to
# issues with some dependencies
set(TOOLCHAIN_FLAGS_DEBUG "-g -fstandalone-debug -O0")
set(TOOLCHAIN_FLAGS_RELEASE "-g -O2 -DNDEBUG")

# Common definitions across c++/c
set(TOOLCHAIN_FLAGS "-Wno-trigraphs -Wno-unused-value -Wno-switch -Wfatal-errors -Wno-deprecated-declarations")
set(TOOLCHAIN_FLAGS "${TOOLCHAIN_FLAGS} -fPIC -msse3 -mssse3 -msse4 -maes -msha ")

# Enable errors for if (val = 1), force use of new c++ 20 'if statement with initializer' feature instead if (val = 1; val)
set(TOOLCHAIN_FLAGS "${TOOLCHAIN_FLAGS} -Werror=parentheses")

# Enable errors for (while obj = ...)
set(TOOLCHAIN_FLAGS "${TOOLCHAIN_FLAGS} -Werror=idiomatic-parentheses")

# Allow various logical operators
set(TOOLCHAIN_FLAGS "${TOOLCHAIN_FLAGS} -Wno-logical-op-parentheses")

# Default flags
set(CMAKE_CXX_FLAGS "-stdlib=libc++ -Winvalid-pch ${TOOLCHAIN_FLAGS}" CACHE STRING "" FORCE)
set(CMAKE_C_FLAGS "-Winvalid-pch ${TOOLCHAIN_FLAGS}" CACHE STRING "" FORCE)

# Catch2 flags
# NOTE: Catch2 flags also set to vcpkg flags, as Catch2 is built as static lib
# and Catch2 cmake/vcpkg flags must be consistent.
set(CMAKE_CXX_FLAGS "${CMAKE_CXX_FLAGS} -DCATCH_CONFIG_NO_POSIX_SIGNALS")
set(CMAKE_C_FLAGS "${CMAKE_C_FLAGS} -DCATCH_CONFIG_NO_POSIX_SIGNALS")

# Set release/debug settings
set(CMAKE_C_FLAGS_DEBUG "${CMAKE_C_FLAGS} ${TOOLCHAIN_FLAGS_DEBUG}" CACHE STRING "" FORCE)
set(CMAKE_C_FLAGS_RELEASE "${CMAKE_C_FLAGS} ${TOOLCHAIN_FLAGS_RELEASE}" CACHE STRING "" FORCE)
set(CMAKE_CXX_FLAGS_DEBUG "${CMAKE_CXX_FLAGS} ${TOOLCHAIN_FLAGS_DEBUG}" CACHE STRING "" FORCE)
set(CMAKE_CXX_FLAGS_RELEASE "${CMAKE_CXX_FLAGS} ${TOOLCHAIN_FLAGS_RELEASE}" CACHE STRING "" FORCE)

set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)

set(CMAKE_DEBUG_POSTFIX "d" CACHE STRING "" FORCE)

# ThreadSanitizer
set(CMAKE_C_FLAGS_TSAN
    "${CMAKE_C_FLAGS_RELEASE} -fsanitize=thread -g -O1"
    CACHE STRING "Flags used by the C compiler during ThreadSanitizer builds."
    FORCE)
set(CMAKE_CXX_FLAGS_TSAN
    "${CMAKE_CXX_FLAGS_RELEASE} -fsanitize=thread -g -O1"
    CACHE STRING "Flags used by the C++ compiler during ThreadSanitizer builds."
    FORCE)

# AddressSanitize
set(CMAKE_C_FLAGS_ASAN
    "${CMAKE_C_FLAGS_RELEASE} -fsanitize=address -fno-optimize-sibling-calls -fsanitize-address-use-after-scope -fno-omit-frame-pointer -g -O1"
    CACHE STRING "Flags used by the C compiler during AddressSanitizer builds."
    FORCE)
set(CMAKE_CXX_FLAGS_ASAN
    "${CMAKE_CXX_FLAGS_RELEASE} -fsanitize=address -fno-optimize-sibling-calls -fsanitize-address-use-after-scope -fno-omit-frame-pointer -g -O1"
    CACHE STRING "Flags used by the C++ compiler during AddressSanitizer builds."
    FORCE)

# LeakSanitizer
set(CMAKE_C_FLAGS_LSAN
    "${CMAKE_C_FLAGS_RELEASE} -fsanitize=leak -fno-omit-frame-pointer -g -O1"
    CACHE STRING "Flags used by the C compiler during LeakSanitizer builds."
    FORCE)
set(CMAKE_CXX_FLAGS_LSAN
    "${CMAKE_CXX_FLAGS_RELEASE} -fsanitize=leak -fno-omit-frame-pointer -g -O1"
    CACHE STRING "Flags used by the C++ compiler during LeakSanitizer builds."
    FORCE)

# MemorySanitizer
set(CMAKE_C_FLAGS_MSAN
    "${CMAKE_C_FLAGS_RELEASE} -fsanitize=memory -fno-optimize-sibling-calls -fsanitize-memory-track-origins=2 -fno-omit-frame-pointer -g -O2"
    CACHE STRING "Flags used by the C compiler during MemorySanitizer builds."
    FORCE)
set(CMAKE_CXX_FLAGS_MSAN
    "${CMAKE_CXX_FLAGS_RELEASE} -fsanitize=memory -fno-optimize-sibling-calls -fsanitize-memory-track-origins=2 -fno-omit-frame-pointer -g -O2"
    CACHE STRING "Flags used by the C++ compiler during MemorySanitizer builds."
    FORCE)

# UndefinedBehaviour
set(CMAKE_C_FLAGS_UBSAN
    "${CMAKE_C_FLAGS_RELEASE} -fsanitize=undefined"
    CACHE STRING "Flags used by the C compiler during UndefinedBehaviourSanitizer builds."
    FORCE)
set(CMAKE_CXX_FLAGS_UBSAN
    "${CMAKE_CXX_FLAGS_RELEASE} -fsanitize=undefined"
    CACHE STRING "Flags used by the C++ compiler during UndefinedBehaviourSanitizer builds."
    FORCE)

# Sanitize: the ASAN flags plus UndefinedBehaviourSanitizer, in one build
# (builder --cmake-config=Sanitize). vptr is off: the vcpkg crashpad has no
# typeinfo for its classes, so the vptr check fails to link (undefined reference
# to typeinfo for crashpad::Settings). Recover is on for ASan so that, with
# halt_on_error=0, one run reports every error instead of stopping at the first.
# SanitizeFull (--cmake-config=SanitizeFull) has the same flags and links vcpkg
# libraries built with ASan, from the -asan triplet.
# In Sanitize libc++ container annotations are off (C++ only): the vcpkg
# libraries are built without ASan, so an inlined push_back there does not
# update the annotation of the vector's unused capacity, while the slow path
# that the engine exports (-export-dynamic) does, and ASan reports
# container-overflow (an AWS SDK vector<string>). Both sides must agree; heap
# checks are not affected. The macro is the one of libc++ 18 (the clang of the
# Sanitizers job); a newer libc++ renames it.
set(CMAKE_C_FLAGS_SANITIZEFULL
    "${CMAKE_C_FLAGS_ASAN} -fsanitize=undefined -fno-sanitize=vptr -fsanitize-recover=address"
    CACHE STRING "Flags used by the C compiler during SanitizeFull (ASan + UBSan, vcpkg with ASan) builds."
    FORCE)
set(CMAKE_CXX_FLAGS_SANITIZEFULL
    "${CMAKE_CXX_FLAGS_ASAN} -fsanitize=undefined -fno-sanitize=vptr -fsanitize-recover=address"
    CACHE STRING "Flags used by the C++ compiler during SanitizeFull (ASan + UBSan, vcpkg with ASan) builds."
    FORCE)
set(CMAKE_C_FLAGS_SANITIZE
    "${CMAKE_C_FLAGS_SANITIZEFULL}"
    CACHE STRING "Flags used by the C compiler during Sanitize (ASan + UBSan) builds."
    FORCE)
set(CMAKE_CXX_FLAGS_SANITIZE
    "${CMAKE_CXX_FLAGS_SANITIZEFULL} -D_LIBCPP_HAS_NO_ASAN"
    CACHE STRING "Flags used by the C++ compiler during Sanitize (ASan + UBSan) builds."
    FORCE)

# We need the linker flags -Xlinker -export-dynamic
# to make the embedded python symbols available (see APPLAT-6500)
set(CMAKE_EXE_LINKER_FLAGS "${CMAKE_EXE_LINKER_FLAGS} \
-Xlinker \
-export-dynamic")

# GNU build-id lets crash minidumps be matched to their .sym files (Crashpad records
# it; dump_syms keys on it). Without it the recorded id is zero and symbolication fails.
# sha1 is GNU ld's default; lld's would be an 8-byte hash
set(CMAKE_EXE_LINKER_FLAGS "${CMAKE_EXE_LINKER_FLAGS} -Wl,--build-id=sha1")
set(CMAKE_SHARED_LINKER_FLAGS "${CMAKE_SHARED_LINKER_FLAGS} -Wl,--build-id=sha1")

# No executable stack: GNU ld asks for one, without a warning in 2.38, when an
# input lacks a .note.GNU-stack section, as Crashpad's capture_context_linux.S
# does. glibc then makes every thread stack of the process executable.
set(CMAKE_EXE_LINKER_FLAGS "${CMAKE_EXE_LINKER_FLAGS} -Wl,-z,noexecstack")
set(CMAKE_SHARED_LINKER_FLAGS "${CMAKE_SHARED_LINKER_FLAGS} -Wl,-z,noexecstack")
set(CMAKE_MODULE_LINKER_FLAGS "${CMAKE_MODULE_LINKER_FLAGS} -Wl,-z,noexecstack")
