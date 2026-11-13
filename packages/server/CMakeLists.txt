# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# This is the main CMake configuration file for the RocketRide Engine project.
# It orchestrates the build of all C++ components including the core library,
# engine library, and the main engine executable.
# =============================================================================

# -----------------------------------------------------------------------------
# CMake minimum version requirement
# We require CMake 3.22+ - set once here for the whole server build
# -----------------------------------------------------------------------------
cmake_minimum_required(VERSION 3.22 FATAL_ERROR)

# -----------------------------------------------------------------------------
# Project directories
# -----------------------------------------------------------------------------
get_filename_component(ROCKETRIDE_PROJECT_ROOT "${CMAKE_CURRENT_LIST_DIR}/../.." ABSOLUTE)
set(ROCKETRIDE_PACKAGES_DIR "${ROCKETRIDE_PROJECT_ROOT}/packages")

if(ROCKETRIDE_OVERLAY_ROOT)
    get_filename_component(ROCKETRIDE_OVERLAY_ROOT "${ROCKETRIDE_OVERLAY_ROOT}" ABSOLUTE)
    set(ROCKETRIDE_DIST_DIR "${ROCKETRIDE_OVERLAY_ROOT}/dist/server")
else()
    set(ROCKETRIDE_DIST_DIR "${ROCKETRIDE_PROJECT_ROOT}/dist/server")
endif()

# -----------------------------------------------------------------------------
# IDE target grouping
# -----------------------------------------------------------------------------
set_property(GLOBAL PROPERTY USE_FOLDERS ON)

# -----------------------------------------------------------------------------
# Display CMake configuration information
# -----------------------------------------------------------------------------
message(STATUS "========================================")
message(STATUS "RocketRide Engine Build Configuration")
message(STATUS "========================================")
message(STATUS "CMake command   : ${CMAKE_COMMAND}")
message(STATUS "      version   : ${CMAKE_VERSION}")
message(STATUS "      generator : ${CMAKE_GENERATOR}")
message(STATUS "      compiler  : ${CMAKE_CXX_COMPILER}")
message(STATUS "Project root    : ${ROCKETRIDE_PROJECT_ROOT}")
message(STATUS "Overlay root    : ${ROCKETRIDE_OVERLAY_ROOT}")
message(STATUS "Dist dir        : ${ROCKETRIDE_DIST_DIR}")

# -----------------------------------------------------------------------------
# Build time measurement (optional)
# Enable with -DSHOW_BUILD_TIME=ON for Makefiles and Ninja generators
# -----------------------------------------------------------------------------
if(SHOW_BUILD_TIME)
    message(STATUS "Build time measurement: ENABLED")
    set_property(GLOBAL PROPERTY RULE_LAUNCH_COMPILE "${CMAKE_COMMAND} -E time")
else()
    message(STATUS "Build time measurement: DISABLED")
endif()

# -----------------------------------------------------------------------------
# Version configuration
# Reads version from package.json if not specified on command line
# -----------------------------------------------------------------------------
if(NOT CMAKE_PROJECT_VERSION)
    # Try to read version from package.json (in project root)
    set(PACKAGE_JSON "${ROCKETRIDE_PROJECT_ROOT}/package.json")
    if(EXISTS "${PACKAGE_JSON}")
        file(READ "${PACKAGE_JSON}" JSON_CONTENT)

        # Extract version string from JSON
        string(REGEX MATCH "\"version\"[ \t]*:[ \t]*\"([^\"]+)\"" _ "${JSON_CONTENT}")

        if(DEFINED CMAKE_MATCH_1)
            set(CMAKE_PROJECT_VERSION "${CMAKE_MATCH_1}.9999")
            message(STATUS "Version (from package.json): ${CMAKE_PROJECT_VERSION}")
        else()
            message(WARNING "Could not parse version from package.json")
        endif()
    else()
        message(WARNING "package.json not found at: ${PACKAGE_JSON}")
    endif()

    # Fall back to default version if not found
    if(NOT CMAKE_PROJECT_VERSION)
        set(CMAKE_PROJECT_VERSION "1.0.0.9999")
        message(STATUS "Version (default): ${CMAKE_PROJECT_VERSION}")
    endif()
else()
    message(STATUS "Version (specified): ${CMAKE_PROJECT_VERSION}")
endif()

# Preserve version for CPack
set(ROCKETRIDE_PROJECT_VERSION "${CMAKE_PROJECT_VERSION}")

# -----------------------------------------------------------------------------
# Installation directory configuration
# By default, install to the build directory
# -----------------------------------------------------------------------------
set(CMAKE_INSTALL_PREFIX "${CMAKE_CURRENT_BINARY_DIR}"
    CACHE PATH "Installation directory (defaults to build directory)" FORCE)

# -----------------------------------------------------------------------------
# Project declaration
# -----------------------------------------------------------------------------
project(RocketRideEngine
    VERSION ${CMAKE_PROJECT_VERSION}
    DESCRIPTION "High-performance data processing engine"
    HOMEPAGE_URL "https://github.com/rocketride/rocketride-engine"
    LANGUAGES CXX C
)

# -----------------------------------------------------------------------------
# C++ standard configuration
# Set once here for every server target; cmake/rocketride-node.cmake mirrors it for node builds
# -----------------------------------------------------------------------------
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# -----------------------------------------------------------------------------
# CMake module path configuration
# Add our custom CMake modules to the search path
# -----------------------------------------------------------------------------
list(APPEND CMAKE_MODULE_PATH
    ${CMAKE_CURRENT_LIST_DIR}/cmake
)

# -----------------------------------------------------------------------------
# vcpkg integration
# Bootstrap and configure vcpkg for dependency management
# -----------------------------------------------------------------------------
include(cmake/setup_vcpkg.cmake)

# -----------------------------------------------------------------------------
# Setup and include rocketride cmake api
# -----------------------------------------------------------------------------
include(cmake/setup.cmake)
include(cmake/rocketride.cmake)

# -----------------------------------------------------------------------------
# Compiler information
# -----------------------------------------------------------------------------
message(STATUS "C compiler  : ${CMAKE_C_COMPILER}")
message(STATUS "C++ compiler: ${CMAKE_CXX_COMPILER}")
message(STATUS "Build type  : ${CMAKE_BUILD_TYPE}")

# -----------------------------------------------------------------------------
# Build options
# -----------------------------------------------------------------------------
option(BUILD_TESTS "Build test suites" ON)
option(BUILD_DOCS "Build documentation" OFF)
option(ENABLE_PYTHON "Enable Python node support" ON)

message(STATUS "Build tests : ${BUILD_TESTS}")
message(STATUS "Build docs  : ${BUILD_DOCS}")
message(STATUS "Python support: ${ENABLE_PYTHON}")
message(STATUS "========================================")

# -----------------------------------------------------------------------------
# Add subdirectories for each component
# Order matters - core must be built before infra, which must be built
# before the engine
# -----------------------------------------------------------------------------
# Note: Java/Tika is built separately via: node scripts/build.js build:tika

# Core library - fundamental utilities and abstractions
add_subdirectory(core)

# Infra library - engine-specific functionality
add_subdirectory(infra)

# The engine: the shared module that carries it and the executable
add_subdirectory(engine)

# C++ nodes, for the VSCode kits; the builder builds each node as a project of its own
if(ROCKETRIDE_CMAKE_KITS)
    set(ROCKETRIDE_SERVER_BUILD_DIR ${CMAKE_BINARY_DIR})
    set(nodeNamesSeen "")

    # An overlay node replaces the project's node of the same name
    foreach(nodesRoot ${ROCKETRIDE_OVERLAY_ROOT} ${ROCKETRIDE_PROJECT_ROOT})
        file(GLOB nodeLists "${nodesRoot}/nodes/src/nodes/*/CMakeLists.txt")

        foreach(nodeList ${nodeLists})
            get_filename_component(nodeDir ${nodeList} DIRECTORY)
            get_filename_component(nodeName ${nodeDir} NAME)

            if(NOT nodeName IN_LIST nodeNamesSeen)
                list(APPEND nodeNamesSeen ${nodeName})
                # Not build/nodes/<name>, the builder's own build of the node
                add_subdirectory(${nodeDir} ${CMAKE_BINARY_DIR}/kits/nodes/${nodeName})
            endif()
        endforeach()
    endforeach()
endif()

# -----------------------------------------------------------------------------
# Testing configuration
# -----------------------------------------------------------------------------
if(BUILD_TESTS)
    enable_testing()
    # Tests are defined within each package's CMakeLists.txt
endif()

# -----------------------------------------------------------------------------
# Include vcpkg as system headers to suppress warnings
# -----------------------------------------------------------------------------
include_directories(SYSTEM ${VCPKG_INSTALLED_TRIPLET_DIR})

# -----------------------------------------------------------------------------
# Export compile commands for IDE integration
# -----------------------------------------------------------------------------
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

