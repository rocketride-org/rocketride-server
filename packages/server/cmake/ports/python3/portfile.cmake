if(VCPKG_TARGET_IS_ANDROID)
    vcpkg_check_linkage(ONLY_DYNAMIC_LIBRARY)
endif()

if(VCPKG_LIBRARY_LINKAGE STREQUAL "dynamic" AND VCPKG_CRT_LINKAGE STREQUAL "static")
    message(STATUS "Warning: Dynamic library with static CRT is not supported. Building static library.")
    set(VCPKG_LIBRARY_LINKAGE static)
endif()

if("extensions" IN_LIST FEATURES)
    if(VCPKG_TARGET_IS_WINDOWS)
        vcpkg_check_linkage(ONLY_DYNAMIC_LIBRARY)
    endif()
    set(PYTHON_HAS_EXTENSIONS ON)
else()
    set(PYTHON_HAS_EXTENSIONS OFF)
endif()

string(REGEX MATCH "^([0-9]+)\\.([0-9]+)\\.([0-9]+)" PYTHON_VERSION "${VERSION}")
set(PYTHON_VERSION_MAJOR "${CMAKE_MATCH_1}")
set(PYTHON_VERSION_MINOR "${CMAKE_MATCH_2}")
set(PYTHON_VERSION_PATCH "${CMAKE_MATCH_3}")

set(PATCHES
    0001-only-build-required-projects.patch
    0003-use-vcpkg-zlib.patch
    0004-devendor-external-dependencies.patch
    0005-dont-copy-vcruntime.patch
    0008-python.pc.patch
    0010-dont-skip-rpath.patch
    0015-dont-use-WINDOWS-def.patch
    0016-undup-ffi-symbols.patch # Required for lld-link.
    0018-fix-sysconfig-include.patch
    0019-fix-ssl-linkage.patch
    0020-Py_NO_LINK_LIB.patch # Remove in 3.14 https://github.com/python/cpython/pull/19740
)

if(VCPKG_LIBRARY_LINKAGE STREQUAL "static")
    list(APPEND PATCHES 0002-static-library.patch)
endif()

if(VCPKG_TARGET_IS_WINDOWS)
    string(COMPARE EQUAL "${VCPKG_LIBRARY_LINKAGE}" "dynamic" PYTHON_ALLOW_EXTENSIONS)
    if(PYTHON_HAS_EXTENSIONS AND NOT PYTHON_ALLOW_EXTENSIONS)
        # This should never be reached due to vcpkg_check_linkage above
        message(FATAL_ERROR "Cannot build python extensions! Python extensions on windows can only be built if python is a dynamic library!")
    endif()
    # The Windows 11 SDK has a problem that causes it to error on the resource files, so we patch that.
    vcpkg_get_windows_sdk(WINSDK_VERSION)
    if("${WINSDK_VERSION}" VERSION_GREATER_EQUAL "10.0.22000")
        list(APPEND PATCHES "0007-workaround-windows-11-sdk-rc-compiler-error.patch")
    endif()
    if(VCPKG_CROSSCOMPILING)
        list(APPEND PATCHES "0016-fix-win-cross.patch")
    else()
        list(APPEND PATCHES "0017-fix-win.patch")
    endif()
endif()

vcpkg_from_github(
    OUT_SOURCE_PATH SOURCE_PATH
    REPO python/cpython
    REF v${VERSION}
    SHA512 39298ac5ee6e751264b196710dff998e4ba530f5ed0cb9ec143c138faf00e32356ff387f71287840e7d0acef855cabd75d71d3d636c23807659e79b1643d891c
    HEAD_REF master
    PATCHES ${PATCHES}
)

vcpkg_replace_string("${SOURCE_PATH}/Makefile.pre.in" "$(INSTALL) -d -m $(DIRMODE)" "$(MKDIR_P)")

function(make_python_pkgconfig)
    cmake_parse_arguments(PARSE_ARGV 0 arg "" "FILE;INSTALL_ROOT;EXEC_PREFIX;INCLUDEDIR;ABIFLAGS" "")

    set(prefix "${CURRENT_PACKAGES_DIR}")
    set(libdir [[${prefix}/lib]])
    set(exec_prefix ${arg_EXEC_PREFIX})
    set(includedir ${arg_INCLUDEDIR})
    set(VERSION "${PYTHON_VERSION_MAJOR}.${PYTHON_VERSION_MINOR}")
    set(ABIFLAGS ${arg_ABIFLAGS})

    string(REPLACE "python" "python-${VERSION}" out_file ${arg_FILE})
    set(out_full_path "${arg_INSTALL_ROOT}/lib/pkgconfig/${out_file}")
    configure_file("${SOURCE_PATH}/Misc/${arg_FILE}.in" ${out_full_path} @ONLY)

    file(READ ${out_full_path} pkgconfig_file)
    string(REPLACE "-lpython${VERSION}" "-lpython${PYTHON_VERSION_MAJOR}${PYTHON_VERSION_MINOR}" pkgconfig_file "${pkgconfig_file}")
    file(WRITE ${out_full_path} "${pkgconfig_file}")
endfunction()

if(VCPKG_TARGET_IS_WINDOWS)
    # Due to the way Python handles C extension modules on Windows, a static python core cannot
    # load extension modules.
    if(PYTHON_HAS_EXTENSIONS)
        find_library(BZ2_RELEASE NAMES bz2 PATHS "${CURRENT_INSTALLED_DIR}/lib" NO_DEFAULT_PATH)
        find_library(BZ2_DEBUG NAMES bz2d PATHS "${CURRENT_INSTALLED_DIR}/debug/lib" NO_DEFAULT_PATH)
        find_library(CRYPTO_RELEASE NAMES libcrypto PATHS "${CURRENT_INSTALLED_DIR}/lib" NO_DEFAULT_PATH)
        find_library(CRYPTO_DEBUG NAMES libcrypto PATHS "${CURRENT_INSTALLED_DIR}/debug/lib" NO_DEFAULT_PATH)
        find_library(EXPAT_RELEASE NAMES libexpat libexpatMD libexpatMT PATHS "${CURRENT_INSTALLED_DIR}/lib" NO_DEFAULT_PATH)
        find_library(EXPAT_DEBUG NAMES libexpatd libexpatdMD libexpatdMT PATHS "${CURRENT_INSTALLED_DIR}/debug/lib" NO_DEFAULT_PATH)
        find_library(FFI_RELEASE NAMES ffi PATHS "${CURRENT_INSTALLED_DIR}/lib" NO_DEFAULT_PATH)
        find_library(FFI_DEBUG NAMES ffi PATHS "${CURRENT_INSTALLED_DIR}/debug/lib" NO_DEFAULT_PATH)
        find_library(LZMA_RELEASE NAMES lzma PATHS "${CURRENT_INSTALLED_DIR}/lib" NO_DEFAULT_PATH)
        find_library(LZMA_DEBUG NAMES lzma PATHS "${CURRENT_INSTALLED_DIR}/debug/lib" NO_DEFAULT_PATH)
        x_vcpkg_pkgconfig_get_modules(PREFIX PC_SQLITE3 MODULES sqlite3 LIBRARIES USE_MSVC_SYNTAX_ON_WINDOWS)
        separate_arguments(SQLITE3_LIBRARIES_DEBUG UNIX_COMMAND "${PC_SQLITE3_LIBRARIES_DEBUG}")
        separate_arguments(SQLITE3_LIBRARIES_RELEASE UNIX_COMMAND "${PC_SQLITE3_LIBRARIES_RELEASE}")
        find_library(SSL_RELEASE NAMES libssl PATHS "${CURRENT_INSTALLED_DIR}/lib" NO_DEFAULT_PATH)
        find_library(SSL_DEBUG NAMES libssl PATHS "${CURRENT_INSTALLED_DIR}/debug/lib" NO_DEFAULT_PATH)
        list(APPEND add_libs_rel "${BZ2_RELEASE};${EXPAT_RELEASE};${FFI_RELEASE};${LZMA_RELEASE};${SQLITE3_LIBRARIES_RELEASE}")
        list(APPEND add_libs_dbg "${BZ2_DEBUG};${EXPAT_DEBUG};${FFI_DEBUG};${LZMA_DEBUG};${SQLITE3_LIBRARIES_DEBUG}")
    else()
        message(STATUS "WARNING: Extensions have been disabled. No C extension modules will be available.")
    endif()
    find_library(ZLIB_RELEASE NAMES z zs zlib PATHS "${CURRENT_INSTALLED_DIR}/lib" NO_DEFAULT_PATH)
    find_library(ZLIB_DEBUG NAMES zd zsd zlibd PATHS "${CURRENT_INSTALLED_DIR}/debug/lib" NO_DEFAULT_PATH)
    list(APPEND add_libs_rel "${ZLIB_RELEASE}")
    list(APPEND add_libs_dbg "${ZLIB_DEBUG}")

    configure_file("${SOURCE_PATH}/PC/pyconfig.h" "${SOURCE_PATH}/PC/pyconfig.h")
    configure_file("${CMAKE_CURRENT_LIST_DIR}/python_vcpkg.props.in" "${SOURCE_PATH}/PCbuild/python_vcpkg.props")
    configure_file("${CMAKE_CURRENT_LIST_DIR}/openssl.props.in" "${SOURCE_PATH}/PCbuild/openssl.props")
    file(WRITE "${SOURCE_PATH}/PCbuild/libffi.props"
        "<?xml version='1.0' encoding='utf-8'?>"
        "<Project xmlns='http://schemas.microsoft.com/developer/msbuild/2003' />"
    )

    list(APPEND VCPKG_CMAKE_CONFIGURE_OPTIONS "-DVCPKG_SET_CHARSET_FLAG=OFF")
    if(PYTHON_HAS_EXTENSIONS)
        set(OPTIONS
            "/p:IncludeExtensions=true"
            "/p:IncludeExternals=true"
            "/p:IncludeCTypes=true"
            "/p:IncludeSSL=true"
            "/p:IncludeTkinter=false"
            "/p:IncludeTests=false"
            "/p:ForceImportBeforeCppTargets=${SOURCE_PATH}/PCbuild/python_vcpkg.props"
        )
    else()
        set(OPTIONS
            "/p:IncludeExtensions=false"
            "/p:IncludeExternals=false"
            "/p:IncludeTests=false"
            "/p:ForceImportBeforeCppTargets=${SOURCE_PATH}/PCbuild/python_vcpkg.props"
        )
    endif()
    if(VCPKG_TARGET_IS_UWP)
        list(APPEND OPTIONS "/p:IncludeUwp=true")
    else()
        list(APPEND OPTIONS "/p:IncludeUwp=false")
    endif()
    if(VCPKG_LIBRARY_LINKAGE STREQUAL "dynamic")
        list(APPEND OPTIONS "/p:_VcpkgPythonLinkage=DynamicLibrary")
    else()
        list(APPEND OPTIONS "/p:_VcpkgPythonLinkage=StaticLibrary")
    endif()

    vcpkg_find_acquire_program(PYTHON3)
    get_filename_component(PYTHON3_DIR "${PYTHON3}" DIRECTORY)
    set(ENV{PythonForBuild} "${PYTHON3_DIR}/python.exe") # PythonForBuild is what's used on windows, despite the readme

    if(VCPKG_CROSSCOMPILING)
        vcpkg_add_to_path("${CURRENT_HOST_INSTALLED_DIR}/manual-tools/${PORT}")
    endif()

    # ROCKETRIDE: profile-guided optimization, as python.org's own Windows builds
    # have it (PCbuild\build.bat --pgo). Only for the native, release-only x64
    # DLL build the engine's triplet asks for; any other shape builds as stock.
    set(PYTHON_PGO OFF)
    if(NOT VCPKG_CROSSCOMPILING
        AND VCPKG_LIBRARY_LINKAGE STREQUAL "dynamic"
        AND VCPKG_TARGET_ARCHITECTURE STREQUAL "x64"
        AND "${VCPKG_BUILD_TYPE}" STREQUAL "release"
        AND NOT VCPKG_TARGET_IS_UWP)
        set(PYTHON_PGO ON)
    endif()

    if(PYTHON_PGO)
        set(pgo_tree "${CURRENT_BUILDTREES_DIR}/${TARGET_TRIPLET}-rel")
        set(pgo_stage "${CURRENT_BUILDTREES_DIR}/${TARGET_TRIPLET}-pgo")
        set(pgo_out "${pgo_tree}/PCbuild/amd64")

        # Pass 1: the instrumented build, into PCbuild/amd64/instrumented. With
        # CPython's test extension modules (_testcapi and the rest), which the
        # training set imports: without them test_int and test_sqlite3 do not
        # run and sqlite3 gets no profile. They are built for this pass only
        # and leave with the instrumented folder, so none is installed
        message(STATUS "PGO pass 1 of 3: instrumented build")
        set(pgo_instrument_options ${OPTIONS})
        list(TRANSFORM pgo_instrument_options REPLACE "^/p:IncludeTests=false$" "/p:IncludeTests=true")
        vcpkg_msbuild_install(
            SOURCE_PATH "${SOURCE_PATH}"
            PROJECT_SUBPATH "PCbuild/pcbuild.proj"
            ADD_BIN_TO_PATH
            NO_INSTALL
            RELEASE_CONFIGURATION PGInstrument
            OPTIONS ${pgo_instrument_options}
            ADDITIONAL_LIBS_RELEASE ${add_libs_rel}
        )

        # Pass 2: CPython's own training set. Its exit code is not the test (a
        # test file may fail for reasons of the build tree); what matters is
        # that the interpreter wrote its counts
        message(STATUS "PGO pass 2 of 3: training (python -m test --pgo)")
        if(NOT EXISTS "${pgo_out}/instrumented/python.exe")
            message(FATAL_ERROR "PGO: the instrumented build left no ${pgo_out}/instrumented/python.exe")
        endif()
        vcpkg_backup_env_variables(VARS PATH PYTHONHOME PYTHONPATH)
        vcpkg_add_to_path(PREPEND "${CURRENT_INSTALLED_DIR}/bin")
        set(ENV{PYTHONHOME} "${pgo_tree}")
        unset(ENV{PYTHONPATH})
        execute_process(
            COMMAND "${pgo_out}/instrumented/python.exe" -m test --pgo
            WORKING_DIRECTORY "${pgo_tree}"
            OUTPUT_FILE "${CURRENT_BUILDTREES_DIR}/pgo-train-${TARGET_TRIPLET}-out.log"
            ERROR_FILE "${CURRENT_BUILDTREES_DIR}/pgo-train-${TARGET_TRIPLET}-err.log"
            RESULT_VARIABLE pgo_train_result
            TIMEOUT 7200
        )
        vcpkg_restore_env_variables(VARS PATH PYTHONHOME PYTHONPATH)
        message(STATUS "PGO training exited with ${pgo_train_result}")
        # A number is the test run's own exit code, which is not the test (see above).
        # Anything else is CMake's word that the run did not end by itself: it hit the
        # timeout, or the interpreter did not start. Counts from a run cut short are
        # not the training set, so the build stops instead of optimizing on them
        if(NOT pgo_train_result MATCHES "^-?[0-9]+$")
            message(FATAL_ERROR
                "PGO: the training run did not finish (${pgo_train_result}). "
                "See ${CURRENT_BUILDTREES_DIR}/pgo-train-${TARGET_TRIPLET}-err.log")
        endif()
        file(GLOB pgo_counts "${pgo_out}/instrumented/python${PYTHON_VERSION_MAJOR}${PYTHON_VERSION_MINOR}!*.pgc")
        if(NOT pgo_counts)
            message(FATAL_ERROR
                "PGO: the training run wrote no profile for the interpreter DLL "
                "(no python${PYTHON_VERSION_MAJOR}${PYTHON_VERSION_MINOR}!*.pgc in ${pgo_out}/instrumented). "
                "See ${CURRENT_BUILDTREES_DIR}/pgo-train-${TARGET_TRIPLET}-err.log")
        endif()

        # Pass 3: the optimized link. vcpkg_msbuild_install starts from a fresh
        # copy of its SOURCE_PATH, so the trained tree is handed to it as the
        # source: it lands back at the path it was built at, objects, counts
        # and all. Build, not Rebuild: a clean would delete what pass 1 made
        message(STATUS "PGO pass 3 of 3: optimized build")
        file(REMOVE_RECURSE "${pgo_stage}")
        file(RENAME "${pgo_tree}" "${pgo_stage}")
        vcpkg_msbuild_install(
            SOURCE_PATH "${pgo_stage}"
            PROJECT_SUBPATH "PCbuild/pcbuild.proj"
            ADD_BIN_TO_PATH
            NO_INSTALL
            RELEASE_CONFIGURATION PGUpdate
            TARGET Build
            OPTIONS ${OPTIONS}
            ADDITIONAL_LIBS_RELEASE ${add_libs_rel}
        )
        file(REMOVE_RECURSE "${pgo_stage}")

        # The instrumented binaries (and pgort140.dll, which is not
        # redistributable) must not be installed: they carry the same names as
        # the optimized ones
        file(REMOVE_RECURSE "${pgo_out}/instrumented")

        # What vcpkg_msbuild_install installs for a release build
        file(GLOB_RECURSE pgo_libs "${pgo_tree}/*.lib")
        file(GLOB_RECURSE pgo_dlls "${pgo_tree}/*.dll")
        file(GLOB_RECURSE pgo_exes "${pgo_tree}/*.exe")
        if(pgo_libs)
            file(COPY ${pgo_libs} DESTINATION "${CURRENT_PACKAGES_DIR}/lib")
        endif()
        if(pgo_dlls)
            file(COPY ${pgo_dlls} DESTINATION "${CURRENT_PACKAGES_DIR}/bin")
        endif()
        if(pgo_exes)
            file(COPY ${pgo_exes} DESTINATION "${CURRENT_PACKAGES_DIR}/tools/${PORT}")
            vcpkg_copy_tool_dependencies("${CURRENT_PACKAGES_DIR}/tools/${PORT}")
        endif()
        vcpkg_copy_pdbs()
    else()
        vcpkg_msbuild_install(
            SOURCE_PATH "${SOURCE_PATH}"
            PROJECT_SUBPATH "PCbuild/pcbuild.proj"
            ADD_BIN_TO_PATH
            OPTIONS ${OPTIONS}
            ADDITIONAL_LIBS_RELEASE ${add_libs_rel}
            ADDITIONAL_LIBS_DEBUG ${add_libs_dbg}
        )
    endif()

    if(NOT VCPKG_CROSSCOMPILING)
        file(GLOB_RECURSE freeze_module "${CURRENT_BUILDTREES_DIR}/${TARGET_TRIPLET}-rel/PCbuild/**/_freeze_module.exe")
        file(COPY "${freeze_module}" DESTINATION "${CURRENT_PACKAGES_DIR}/manual-tools/${PORT}")
        vcpkg_copy_tool_dependencies("${CURRENT_PACKAGES_DIR}/manual-tools/${PORT}")
    endif()

    # The extension modules must be placed in the DLLs directory, so we can't use vcpkg_copy_tools()
    if(PYTHON_HAS_EXTENSIONS)
        file(GLOB_RECURSE PYTHON_EXTENSIONS_RELEASE "${CURRENT_BUILDTREES_DIR}/${TARGET_TRIPLET}-rel/*.pyd")
        file(COPY ${PYTHON_EXTENSIONS_RELEASE} DESTINATION "${CURRENT_PACKAGES_DIR}/bin")
        file(COPY ${PYTHON_EXTENSIONS_RELEASE} DESTINATION "${CURRENT_PACKAGES_DIR}/tools/${PORT}/DLLs")
        vcpkg_copy_tool_dependencies("${CURRENT_PACKAGES_DIR}/tools/${PORT}/DLLs")
        file(REMOVE "${CURRENT_PACKAGES_DIR}/tools/${PORT}/DLLs/python${PYTHON_VERSION_MAJOR}${PYTHON_VERSION_MINOR}.dll")

        file(GLOB_RECURSE PYTHON_EXTENSIONS_DEBUG "${CURRENT_BUILDTREES_DIR}/${TARGET_TRIPLET}-dbg/*.pyd")
        file(COPY ${PYTHON_EXTENSIONS_DEBUG} DESTINATION "${CURRENT_PACKAGES_DIR}/debug/bin")
    endif()

    file(COPY "${SOURCE_PATH}/Include/" "${SOURCE_PATH}/PC/pyconfig.h"
        DESTINATION "${CURRENT_PACKAGES_DIR}/include/python${PYTHON_VERSION_MAJOR}.${PYTHON_VERSION_MINOR}"
        FILES_MATCHING PATTERN *.h
    )
    file(COPY "${SOURCE_PATH}/Lib" DESTINATION "${CURRENT_PACKAGES_DIR}/tools/${PORT}")

    # Remove any extension libraries and other unversioned binaries that could conflict with the python2 port.
    # You don't need to link against these anyway.
    file(GLOB PYTHON_LIBS
        "${CURRENT_PACKAGES_DIR}/lib/*.lib"
        "${CURRENT_PACKAGES_DIR}/debug/lib/*.lib"
    )
    list(FILTER PYTHON_LIBS EXCLUDE REGEX [[python[0-9]*(_d)?\.lib$]])
    file(GLOB PYTHON_INSTALLERS "${CURRENT_PACKAGES_DIR}/tools/${PORT}/wininst-*.exe")
    file(REMOVE ${PYTHON_LIBS} ${PYTHON_INSTALLERS})

    # pkg-config files
    if(NOT DEFINED VCPKG_BUILD_TYPE OR VCPKG_BUILD_TYPE STREQUAL "release")
        make_python_pkgconfig(FILE python.pc INSTALL_ROOT ${CURRENT_PACKAGES_DIR}
            EXEC_PREFIX "\${prefix}/tools/${PORT}" INCLUDEDIR [[${prefix}/include]] ABIFLAGS "")
        make_python_pkgconfig(FILE python-embed.pc INSTALL_ROOT ${CURRENT_PACKAGES_DIR}
            EXEC_PREFIX "\${prefix}/tools/${PORT}" INCLUDEDIR [[${prefix}/include]] ABIFLAGS "")
    endif()

    if(NOT DEFINED VCPKG_BUILD_TYPE OR VCPKG_BUILD_TYPE STREQUAL "debug")
        make_python_pkgconfig(FILE python.pc INSTALL_ROOT "${CURRENT_PACKAGES_DIR}/debug"
            EXEC_PREFIX "\${prefix}/../tools/${PORT}" INCLUDEDIR [[${prefix}/../include]] ABIFLAGS "_d")
        make_python_pkgconfig(FILE python-embed.pc INSTALL_ROOT "${CURRENT_PACKAGES_DIR}/debug"
            EXEC_PREFIX "\${prefix}/../tools/${PORT}" INCLUDEDIR [[${prefix}/../include]] ABIFLAGS "_d")
    endif()

    vcpkg_fixup_pkgconfig()

    # Remove static library belonging to executable
    if (VCPKG_LIBRARY_LINKAGE STREQUAL "static")
        if (EXISTS "${CURRENT_PACKAGES_DIR}/lib/python.lib")
            file(MAKE_DIRECTORY "${CURRENT_PACKAGES_DIR}/lib/manual-link")
            file(RENAME "${CURRENT_PACKAGES_DIR}/lib/python.lib"
                "${CURRENT_PACKAGES_DIR}/lib/manual-link/python.lib")
        endif()
        if (EXISTS "${CURRENT_PACKAGES_DIR}/debug/lib/python_d.lib")
            file(MAKE_DIRECTORY "${CURRENT_PACKAGES_DIR}/debug/lib/manual-link")
            file(RENAME "${CURRENT_PACKAGES_DIR}/debug/lib/python_d.lib"
                "${CURRENT_PACKAGES_DIR}/debug/lib/manual-link/python_d.lib")
        endif()
    endif()
else()
    # The Python Stable ABI, `libpython3.so` is not produced by the upstream build system with --with-pydebug option
    if(VCPKG_LIBRARY_LINKAGE STREQUAL "dynamic" AND NOT VCPKG_BUILD_TYPE)
        set(VCPKG_POLICY_MISMATCHED_NUMBER_OF_BINARIES enabled)
    endif()

    set(OPTIONS
        "--with-openssl=${CURRENT_INSTALLED_DIR}"
        "--without-ensurepip"
        "--with-suffix="
        "--with-system-expat"
        "--disable-test-modules"
    )
    if(VCPKG_TARGET_IS_OSX OR VCPKG_TARGET_IS_BSD)
        list(APPEND OPTIONS "LIBS=-liconv -lintl")
    endif()

    if("readline" IN_LIST FEATURES)
        list(APPEND OPTIONS "--with-readline")
    else()
        list(APPEND OPTIONS "--without-readline")
    endif()

    if(VCPKG_TARGET_IS_ANDROID)
        list(APPEND OPTIONS "--without-static-libpython" )
        list(APPEND VCPKG_CMAKE_CONFIGURE_OPTIONS "-DANDROID_NO_UNDEFINED=OFF")
    endif()

    if(VCPKG_CROSSCOMPILING)
        # Cannot not run target executables during configure
        if(NOT PYTHON3_BUGGY_GETADDRINFO)
            list(APPEND OPTIONS "ac_cv_buggy_getaddrinfo=no")
        endif()
        if(NOT PYTHON3_NO_PTMX)
            list(APPEND OPTIONS "ac_cv_file__dev_ptmx=yes" "ac_cv_file__dev_ptc=no")
        endif()
    endif()

    # The version of the build Python must match the version of the cross compiled host Python.
    # https://docs.python.org/3/using/configure.html#cross-compiling-options
    if(VCPKG_CROSSCOMPILING)
        set(_python_for_build "${CURRENT_HOST_INSTALLED_DIR}/tools/python3/python${PYTHON_VERSION_MAJOR}.${PYTHON_VERSION_MINOR}")
        list(APPEND OPTIONS "--with-build-python=${_python_for_build}")
    endif()

    # ROCKETRIDE: Linux builds the interpreter with ThinLTO; macOS stays as
    # stock (not measured there); neither uses PGO (--enable-optimizations).
    # Linux: --with-lto=thin makes libpython's objects LLVM bitcode, which GNU
    # ld cannot read, so the engine library links with lld (see engLib's
    # CMakeLists.txt), as python3's own links do (-fuse-ld=lld comes from the
    # triplet's VCPKG_LINKER_FLAGS). configure looks for an unversioned llvm-ar
    # on the PATH, which a versioned clang install lacks, so the compiler's own
    # is passed. That llvm-ar and the ld.lld clang runs must be from the
    # compiler's LLVM or a newer one: an older one cannot read the bitcode, and
    # the build would stop deep in its log.
    if(VCPKG_TARGET_IS_LINUX)
        # vcpkg_cmake_get_vars comes with vcpkg-make (a dependency of this port)
        vcpkg_cmake_get_vars(cmake_vars_file)
        include("${cmake_vars_file}")
        set(lto_cc "${VCPKG_DETECTED_CMAKE_C_COMPILER}")
        execute_process(COMMAND "${lto_cc}" --version OUTPUT_VARIABLE lto_cc_version ERROR_QUIET)
        set(lto_major "")
        if(lto_cc_version MATCHES "clang version ([0-9]+)")
            set(lto_major "${CMAKE_MATCH_1}")
        endif()
        if(NOT lto_major)
            message(FATAL_ERROR "python3 is built with --with-lto=thin on Linux, which needs clang, "
                "and the compiler is not clang: ${lto_cc}")
        endif()
        # configure picks its LTO tools by the compiler's name (case $CC in *clang*)
        get_filename_component(lto_cc_name "${lto_cc}" NAME)
        if(NOT lto_cc_name MATCHES "clang")
            message(FATAL_ERROR "python3 is built with --with-lto=thin on Linux, and its configure "
                "takes the compiler for clang only when its name has \"clang\" in it: ${lto_cc}. "
                "Set CC to a clang path, such as clang or clang-${lto_major}.")
        endif()
        # What to install when clang finds none of the tool, or one from an older LLVM
        set(lto_fix_none_llvm-ar "install llvm-${lto_major} (apt) or llvm (dnf)")
        string(CONCAT lto_fix_older_llvm-ar "install llvm-${lto_major} and point that llvm-ar at its "
            "llvm-ar-${lto_major} (apt), or put LLVM ${lto_major}'s llvm-ar there")
        set(lto_fix_none_ld.lld "install lld-${lto_major} (apt) or lld (dnf)")
        string(CONCAT lto_fix_older_ld.lld "point that ld.lld (the path shown) at ld.lld-${lto_major}, "
            "or remove the unversioned lld package (apt); install lld (dnf)")
        foreach(lto_tool IN ITEMS llvm-ar ld.lld)
            execute_process(COMMAND "${lto_cc}" -print-prog-name=${lto_tool}
                OUTPUT_VARIABLE lto_path OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET)
            string(CONCAT lto_needs "python3 --with-lto=thin needs the ${lto_tool} of the clang that compiles "
                "(${lto_cc}, LLVM ${lto_major}) or a newer one, and ")
            # clang prints the bare name when it finds none
            if(NOT IS_ABSOLUTE "${lto_path}" OR NOT EXISTS "${lto_path}")
                message(FATAL_ERROR "${lto_needs}clang finds none: ${lto_fix_none_${lto_tool}}")
            endif()
            # "LLVM version 18.1.8" (llvm-ar), "Ubuntu LLD 18.1.8 (compatible with GNU linkers)" (ld.lld)
            execute_process(COMMAND "${lto_path}" --version
                RESULT_VARIABLE lto_result OUTPUT_VARIABLE lto_version ERROR_QUIET)
            set(lto_tool_major "")
            if(lto_version MATCHES "(LLVM version|LLD) ([0-9]+)")
                set(lto_tool_major "${CMAKE_MATCH_2}")
            endif()
            set(lto_is "")
            if(NOT lto_result EQUAL 0)
                set(lto_is "cannot be run (${lto_result})")
            elseif(NOT lto_tool_major)
                set(lto_is "does not say its LLVM version")
            elseif(lto_tool_major LESS lto_major)
                set(lto_is "is from LLVM ${lto_tool_major}, older than the compiler's ${lto_major}")
            endif()
            if(lto_is)
                message(FATAL_ERROR "${lto_needs}the one clang runs, ${lto_path}, ${lto_is}: "
                    "${lto_fix_older_${lto_tool}}")
            endif()
            set(lto_path_${lto_tool} "${lto_path}")
        endforeach()
        list(APPEND OPTIONS "--with-lto=thin" "LLVM_AR=${lto_path_llvm-ar}")
    endif()

    vcpkg_make_configure(
        SOURCE_PATH "${SOURCE_PATH}"
        AUTORECONF
        DEFAULT_OPTIONS_EXCLUDE "^--(disable|enable)-static"
        OPTIONS
            ${OPTIONS}
            py_cv_module__curses=n/a
            py_cv_module__curses_panel=n/a
            py_cv_module__tkinter=n/a
        OPTIONS_DEBUG
            "--with-pydebug"
            "vcpkg_rpath=${CURRENT_INSTALLED_DIR}/debug/lib"
        OPTIONS_RELEASE
            "vcpkg_rpath=${CURRENT_INSTALLED_DIR}/lib"
    )
    vcpkg_make_install(TARGETS altinstall)

    file(COPY "${CURRENT_PACKAGES_DIR}/tools/${PORT}/bin/" DESTINATION "${CURRENT_PACKAGES_DIR}/tools/${PORT}")

    # Makefiles, c files, __pycache__, and other junk.
    file(GLOB PYTHON_LIB_DIRS LIST_DIRECTORIES true
        "${CURRENT_PACKAGES_DIR}/lib/python${PYTHON_VERSION_MAJOR}.${PYTHON_VERSION_MINOR}/*"
        "${CURRENT_PACKAGES_DIR}/debug/lib/python${PYTHON_VERSION_MAJOR}.${PYTHON_VERSION_MINOR}/*")
    list(FILTER PYTHON_LIB_DIRS INCLUDE REGEX [[config-[0-9].*.*]])
    file(REMOVE_RECURSE ${PYTHON_LIB_DIRS})

    file(REMOVE_RECURSE "${CURRENT_PACKAGES_DIR}/bin")
    file(REMOVE_RECURSE "${CURRENT_PACKAGES_DIR}/debug/bin")
    file(REMOVE_RECURSE "${CURRENT_PACKAGES_DIR}/debug/include")
    file(REMOVE_RECURSE "${CURRENT_PACKAGES_DIR}/debug/share")
    file(REMOVE_RECURSE "${CURRENT_PACKAGES_DIR}/include/python${PYTHON_VERSION_MAJOR}.${PYTHON_VERSION_MINOR}d")
    file(REMOVE_RECURSE "${CURRENT_PACKAGES_DIR}/share/${PORT}/man1")
    file(REMOVE_RECURSE "${CURRENT_PACKAGES_DIR}/tools/${PORT}/bin")
    file(REMOVE_RECURSE "${CURRENT_PACKAGES_DIR}/tools/${PORT}/debug")

    vcpkg_fixup_pkgconfig()

    # Perform some post-build checks on modules
    file(GLOB python_libs_dynload_debug LIST_DIRECTORIES false "${CURRENT_PACKAGES_DIR}/debug/lib/python${PYTHON_VERSION_MAJOR}.${PYTHON_VERSION_MINOR}/lib-dynload/*.so*")
    file(GLOB python_libs_dynload_release LIST_DIRECTORIES false "${CURRENT_PACKAGES_DIR}/lib/python${PYTHON_VERSION_MAJOR}.${PYTHON_VERSION_MINOR}/lib-dynload/*.so*")
    set(python_libs_dynload_failed_debug ${python_libs_dynload_debug})
    set(python_libs_dynload_failed_release ${python_libs_dynload_release})
    list(FILTER python_libs_dynload_failed_debug INCLUDE REGEX ".*_failed\.so.*")
    list(FILTER python_libs_dynload_failed_release INCLUDE REGEX ".*_failed\.so.*")
    if(python_libs_dynload_failed_debug OR python_libs_dynload_failed_release)
        list(JOIN python_libs_dynload_failed_debug "\n" python_libs_dynload_failed_debug_str)
        list(JOIN python_libs_dynload_failed_release "\n" python_libs_dynload_failed_release_str)
        message(FATAL_ERROR "There should be no modules with \"_failed\" suffix:\n${python_libs_dynload_failed_debug_str}\n${python_libs_dynload_failed_release_str}")
    endif()
    if(NOT VCPKG_BUILD_TYPE)
        list(LENGTH python_libs_dynload_release python_libs_dynload_release_length)
        list(LENGTH python_libs_dynload_debug python_libs_dynload_debug_length)
        if(NOT python_libs_dynload_release_length STREQUAL python_libs_dynload_debug_length)
            message(FATAL_ERROR "Mismatched number of modules: ${python_libs_dynload_debug_length} in debug, ${python_libs_dynload_release_length} in release")
        endif()
    endif()
endif()

vcpkg_install_copyright(FILE_LIST "${SOURCE_PATH}/LICENSE")

file(READ "${CMAKE_CURRENT_LIST_DIR}/usage" usage)
if(VCPKG_TARGET_IS_WINDOWS)
    if(PYTHON_HAS_EXTENSIONS)
        file(READ "${CMAKE_CURRENT_LIST_DIR}/usage.win" usage_extra)
    else()
        set(usage_extra "")
    endif()
else()
    file(READ "${CMAKE_CURRENT_LIST_DIR}/usage.unix" usage_extra)
endif()
string(REPLACE "@PYTHON_VERSION_MINOR@" "${PYTHON_VERSION_MINOR}" usage_extra "${usage_extra}")
file(WRITE "${CURRENT_PACKAGES_DIR}/share/${PORT}/usage" "${usage}\n${usage_extra}")

function(_generate_finder)
    cmake_parse_arguments(PythonFinder "NO_OVERRIDE;SUPPORTS_ARTIFACTS_PREFIX" "DIRECTORY;PREFIX" "" ${ARGN})
    configure_file(
        "${CMAKE_CURRENT_LIST_DIR}/vcpkg-cmake-wrapper.cmake"
        "${CURRENT_PACKAGES_DIR}/share/${PythonFinder_DIRECTORY}/vcpkg-cmake-wrapper.cmake"
        @ONLY
    )
endfunction()

message(STATUS "Installing cmake wrappers")
_generate_finder(DIRECTORY "python" PREFIX "Python" SUPPORTS_ARTIFACTS_PREFIX)
_generate_finder(DIRECTORY "python3" PREFIX "Python3" SUPPORTS_ARTIFACTS_PREFIX)
_generate_finder(DIRECTORY "pythoninterp" PREFIX "PYTHON" NO_OVERRIDE)

if (NOT VCPKG_TARGET_IS_WINDOWS)
    function(replace_dirs_in_config_file python_config_file)
        vcpkg_replace_string("${python_config_file}" "${CURRENT_INSTALLED_DIR}" "' + _base + '")
        vcpkg_replace_string("${python_config_file}" "${CURRENT_HOST_INSTALLED_DIR}" "' + _base + '/../${HOST_TRIPLET}" IGNORE_UNCHANGED)
        vcpkg_replace_string("${python_config_file}" "${CURRENT_PACKAGES_DIR}" "' + _base + '")
        vcpkg_replace_string("${python_config_file}" "${CURRENT_BUILDTREES_DIR}" "not/existing")
    endfunction()

    if(NOT DEFINED VCPKG_BUILD_TYPE OR VCPKG_BUILD_TYPE STREQUAL "release")
        file(GLOB python_config_files "${CURRENT_PACKAGES_DIR}/lib/python${PYTHON_VERSION_MAJOR}.${PYTHON_VERSION_MINOR}/_sysconfigdata*")
        list(POP_FRONT python_config_files python_config_file)
        vcpkg_replace_string("${python_config_file}" "# system configuration generated and used by the sysconfig module" "# system configuration generated and used by the sysconfig module\nimport os\n_base = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))\n")
        replace_dirs_in_config_file("${python_config_file}")
    endif()

    if(NOT DEFINED VCPKG_BUILD_TYPE OR VCPKG_BUILD_TYPE STREQUAL "debug")
        file(GLOB python_config_files "${CURRENT_PACKAGES_DIR}/debug/lib/python${PYTHON_VERSION_MAJOR}.${PYTHON_VERSION_MINOR}/_sysconfigdata*")
        list(POP_FRONT python_config_files python_config_file)
        vcpkg_replace_string("${python_config_file}" "# system configuration generated and used by the sysconfig module" "# system configuration generated and used by the sysconfig module\nimport os\n_base = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))\n")
        replace_dirs_in_config_file("${python_config_file}")
    endif()
endif()

if(NOT VCPKG_TARGET_IS_WINDOWS)
  file(COPY_FILE "${CURRENT_PACKAGES_DIR}/tools/python3/python3.${PYTHON_VERSION_MINOR}" "${CURRENT_PACKAGES_DIR}/tools/python3/python3")
endif()

configure_file("${CMAKE_CURRENT_LIST_DIR}/vcpkg-port-config.cmake" "${CURRENT_PACKAGES_DIR}/share/${PORT}/vcpkg-port-config.cmake" @ONLY)

# For testing
block()
  include("${CURRENT_PACKAGES_DIR}/share/${PORT}/vcpkg-port-config.cmake")
  set(CURRENT_HOST_INSTALLED_DIR "${CURRENT_PACKAGES_DIR}")
  set(CURRENT_INSTALLED_DIR "${CURRENT_PACKAGES_DIR}")
  vcpkg_get_vcpkg_installed_python(VCPKG_PYTHON3)
endblock()
