cmake_minimum_required(VERSION 3.18)
project(arcs_wisecode_comparison LANGUAGES C CXX)

# Keep the ARCS compiler options, transport, Rust store, Jerasure and GF-Complete.
# All changes to targets below are local to this separate CMake build tree.
get_filename_component(ARCS_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/../../.." ABSOLUTE)
set(BUILD_TESTING OFF CACHE BOOL "" FORCE)
set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}")
add_subdirectory("${ARCS_ROOT}" arcs EXCLUDE_FROM_ALL)

set_property(TARGET arcs_codec PROPERTY SOURCES "${CMAKE_CURRENT_SOURCE_DIR}/wise.cc")
set_property(TARGET arcs_worker PROPERTY SOURCES "${CMAKE_BINARY_DIR}/worker_core.cc")
set_property(TARGET arcs_control PROPERTY SOURCES
  "${ARCS_ROOT}/core/coord_core.cc"
  "${CMAKE_BINARY_DIR}/BlockTasks.cc"
  "${ARCS_ROOT}/scheduler/policy.cc")
target_include_directories(arcs_control PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}")
target_include_directories(arcs_worker PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}")

add_executable(test_wise test_wise.cc)
target_compile_features(test_wise PRIVATE cxx_std_20)
target_link_libraries(test_wise PRIVATE arcs_codec)
