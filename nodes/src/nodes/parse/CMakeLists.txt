cmake_minimum_required(VERSION 3.22 FATAL_ERROR)

project(parse LANGUAGES CXX C)

# Everything a C++ node needs to build - see rocketride_add_node for what the
# target gets wired up with
include(${ROCKETRIDE_PACKAGES_DIR}/server/cmake/rocketride-node.cmake)

# The target name is the library base name, and must match the "path" field of
# services.json - that is how the engine finds this library
rocketride_add_node(parse
    scripts/tasks.js
    lib/parse/*)

# ICU, to normalize the text Tika extracts
find_package(ICU REQUIRED COMPONENTS i18n)
target_link_libraries(parse PRIVATE ICU::i18n)
