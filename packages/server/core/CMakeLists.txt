#
# Do not want on new boost version library. The port does not know about
# the latest version, but it should be okay
#
set(Boost_NO_WARN_NEW_VERSIONS 1)

# Generate version.h from version.h.in, which contains the metadata for the build (version, git commit hash, etc.)
# Before core: its sources are globbed with CONFIGURE_DEPENDS (rocketride_load_sources), and a header
# written after that glob is a file "added" at the first build, which re-runs CMake mid-build. On macOS
# that re-run resolves Homebrew's ICU instead of vcpkg's and fails, so the header must exist first.
configure_file(
    ${CMAKE_CURRENT_SOURCE_DIR}/../cmake/version.h.in
    ${CMAKE_CURRENT_SOURCE_DIR}/src/application/version.h
    @ONLY)
rocketride_msg("Configured version.h")

# Add the core library
add_subdirectory(src)

# And its unit test
if(NOT DEFINED ENV{CMAKE_DEVMODE})
    add_subdirectory(tests)
endif()

set(CMAKE_VERBOSE_MAKEFILE ON)
