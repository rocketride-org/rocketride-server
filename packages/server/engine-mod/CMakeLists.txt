# The shared engine module: engLib behind the engine_run() facade, imported by
# engine.exe and by C++ node DLLs
add_library(engineMod SHARED
    include/engine.h
    src/engine.cpp
    src/engine.test.cpp
)

set_target_properties(engineMod PROPERTIES
    OUTPUT_NAME engine
    PDB_NAME engine.dll)

# BUILD_ENGLIB matches engLib's PCH
target_compile_definitions(engineMod PRIVATE ENGINE_MOD_EXPORT BUILD_ENGLIB)

target_include_directories(engineMod PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/include)

# Whole-archive engLib to retain its registration objects, which nothing
# references directly. Explicit flags rather than $<LINK_LIBRARY:WHOLE_ARCHIVE,..>
# which needs CMake 3.24+, newer than Ubuntu 22.04 ships.
if(ROCKETRIDE_PLAT_WIN)
    target_link_libraries(engineMod PRIVATE engLib)
    target_link_options(engineMod PRIVATE "/WHOLEARCHIVE:$<TARGET_FILE:engLib>")
elseif(ROCKETRIDE_PLAT_MAC)
    target_link_libraries(engineMod PRIVATE engLib)
    target_link_options(engineMod PRIVATE "LINKER:-force_load,$<TARGET_FILE:engLib>")
else()
    # GNU ld is positional, so these bracket the archive here rather than in
    # target_link_options
    target_link_libraries(engineMod PRIVATE
        -Wl,--whole-archive engLib -Wl,--no-whole-archive)
    # Calls between functions of this module, the embedded Python's included,
    # go direct instead of through the PLT, so Python code runs faster. Code
    # outside the module can no longer replace them for the module's own calls.
    target_link_options(engineMod PRIVATE "LINKER:-Bsymbolic-functions")

    # Only the names in exports.map leave the module. No list on Windows, which
    # exports what is marked dllexport, nor on macOS, where a library's import
    # names the library it comes from
    set(engineExports "${CMAKE_CURRENT_SOURCE_DIR}/exports.map")
    target_link_options(engineMod PRIVATE "LINKER:--version-script=${engineExports}")
    set_property(TARGET engineMod APPEND PROPERTY LINK_DEPENDS "${engineExports}")
endif()

rocketride_set_common_target_options(engineMod)

rocketride_configure_jvm_linkage(engineMod)

# This module carries the NEEDED entry for libjvm.so, and GNU ld resolves a
# shared library's own dependencies when linking against it, so consumers need a
# link-time search path to the JDK. At runtime the module's own RUNPATH covers it.
if(ROCKETRIDE_PLAT_LIN)
    target_link_options(engineMod INTERFACE
        "LINKER:-rpath-link,${CMAKE_BINARY_DIR}/java/jdk/lib/server")
endif()

target_precompile_headers(engineMod REUSE_FROM engLib)

# Both copies hang off engineMod, not engine: editing engLib relinks only this
# module, and the launcher does not rebuild, so copies on that target are skipped
add_custom_command(TARGET engineMod POST_BUILD
    COMMAND ${CMAKE_COMMAND} -E copy_if_different $<TARGET_FILE:engineMod> $<TARGET_FILE_DIR:engine>
    COMMENT "Copying $<TARGET_FILE_NAME:engineMod> next to $<TARGET_FILE_NAME:engine>")

# Mirror the exe -> dist/server copy that rocketride_add_executable performs
if(ROCKETRIDE_CMAKE_KITS)
    # Copy import library on Windows
    set(copyEngineModImport "")
    if(ROCKETRIDE_PLAT_WIN)
        set(copyEngineModImport COMMAND ${CMAKE_COMMAND} -E copy_if_different
            $<TARGET_LINKER_FILE:engineMod> "${ROCKETRIDE_DIST_DIR}/")
    endif()

    add_custom_command(TARGET engineMod POST_BUILD
        COMMAND ${CMAKE_COMMAND} -E make_directory "${ROCKETRIDE_DIST_DIR}"
        COMMAND ${CMAKE_COMMAND} -E copy_if_different $<TARGET_FILE:engineMod> "${ROCKETRIDE_DIST_DIR}/"
        ${copyEngineModImport}
        COMMENT "Copying $<TARGET_FILE_NAME:engineMod> to dist/server")
endif()

# And the node test binary, which hosts this module the way engine does
if(NOT DEFINED ENV{CMAKE_DEVMODE})
    add_subdirectory(test)
endif()
