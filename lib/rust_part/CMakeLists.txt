find_program(ARCS_CARGO_EXECUTABLE cargo REQUIRED)
set(ARCS_RUST_TARGET_DIR "${CMAKE_BINARY_DIR}/rust-target")
set(ARCS_RUST_ARCHIVE "${ARCS_RUST_TARGET_DIR}/release/libarcs_local_store.a")
add_custom_command(
  OUTPUT "${ARCS_RUST_ARCHIVE}"
  COMMAND "${CMAKE_COMMAND}" -E env "CARGO_TARGET_DIR=${ARCS_RUST_TARGET_DIR}"
    "${ARCS_CARGO_EXECUTABLE}" build --release --offline --locked
    --manifest-path "${CMAKE_CURRENT_SOURCE_DIR}/Cargo.toml"
  DEPENDS Cargo.toml Cargo.lock src/lib.rs src/store_impl/mod.rs
    src/store_impl/local_filesystem.rs src/ffi/mod.rs src/ffi/local_file_system.rs
  WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}"
  COMMENT "Building the file-only Rust storage from source (offline)"
  VERBATIM)
add_custom_target(arcs_rust_store_build DEPENDS "${ARCS_RUST_ARCHIVE}")
add_library(arcs_rust_store STATIC IMPORTED GLOBAL)
set_target_properties(arcs_rust_store PROPERTIES IMPORTED_LOCATION "${ARCS_RUST_ARCHIVE}")
add_dependencies(arcs_rust_store arcs_rust_store_build)
add_library(arcs_store INTERFACE)
target_link_libraries(arcs_store INTERFACE arcs_rust_store ${CMAKE_DL_LIBS} Threads::Threads)
target_include_directories(arcs_store INTERFACE "${PROJECT_SOURCE_DIR}")
