# The implementations copied from NCBlob stay in their original ec/ and lib/
# layout. This target intentionally omits Lonse and application metadata.
if(NOT TARGET ec_jerasure)
  add_subdirectory(${PROJECT_SOURCE_DIR}/lib/ec ${PROJECT_BINARY_DIR}/lib/ec)
endif()

add_library(arcs_codec STATIC
  erasure_code.cc
  str_util.cc
  ec_intf.cc
  clay/erasure_code_clay.cc
  clay/erasure_code_clay_factory.cc
  jerasure/erasure_code_jerasure.cc
  jerasure/erasure_code_jerasure_factory.cc)
target_include_directories(arcs_codec PUBLIC
  ${PROJECT_SOURCE_DIR}
  ${CMAKE_CURRENT_SOURCE_DIR}/include
  ${PROJECT_SOURCE_DIR}/lib/json/include)
target_include_directories(arcs_codec PRIVATE
  ${CMAKE_CURRENT_SOURCE_DIR}
  ${CMAKE_CURRENT_SOURCE_DIR}/clay
  ${CMAKE_CURRENT_SOURCE_DIR}/jerasure)
target_include_directories(arcs_codec SYSTEM PUBLIC ${ARCS_CEPH_INCLUDE_DIR})
target_link_libraries(arcs_codec PUBLIC ec_jerasure ${ARCS_RADOS_LIBRARY} arcs_common)
