cmake_minimum_required(VERSION 3.22)

project(
  uav_edge_agent
  VERSION 0.1.0
  DESCRIPTION "Process-separated C++20 UAV Edge Companion Agent"
  LANGUAGES C CXX
)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

option(EDGE_ENABLE_SANITIZERS "Enable AddressSanitizer and UndefinedBehaviorSanitizer" OFF)
option(EDGE_BUILD_TESTS "Build GoogleTest unit tests" ON)
option(EDGE_BUILD_GRPC "Build gRPC uplink client and edge-agent daemon when gRPC is available" ON)

include(FetchContent)
find_package(Threads REQUIRED)

add_library(edge_warnings INTERFACE)
target_compile_options(
  edge_warnings
  INTERFACE
    $<$<COMPILE_LANGUAGE:CXX>:-Wall>
    $<$<COMPILE_LANGUAGE:CXX>:-Wextra>
    $<$<COMPILE_LANGUAGE:CXX>:-Werror>
    $<$<COMPILE_LANGUAGE:CXX>:-Wpedantic>
    $<$<COMPILE_LANGUAGE:CXX>:-Wconversion>
    $<$<COMPILE_LANGUAGE:CXX>:-Wsign-conversion>
)

if(EDGE_ENABLE_SANITIZERS)
  target_compile_options(
    edge_warnings
    INTERFACE
      -fsanitize=address,undefined
      -fno-omit-frame-pointer
      -O1
      -g
  )
  target_link_options(
    edge_warnings
    INTERFACE
      -fsanitize=address,undefined
  )
endif()

# --- SQLite3 (prefer system libsqlite3-dev; fall back to official amalgamation) ---
find_package(SQLite3 QUIET)
if(NOT SQLite3_FOUND)
  FetchContent_Declare(
    sqlite3_amalgamation
    URL https://www.sqlite.org/2024/sqlite-amalgamation-3470200.zip
    DOWNLOAD_EXTRACT_TIMESTAMP TRUE
  )
  FetchContent_MakeAvailable(sqlite3_amalgamation)

  add_library(sqlite3_bundled STATIC ${sqlite3_amalgamation_SOURCE_DIR}/sqlite3.c)
  target_include_directories(sqlite3_bundled SYSTEM PUBLIC ${sqlite3_amalgamation_SOURCE_DIR})
  target_compile_definitions(sqlite3_bundled PRIVATE SQLITE_THREADSAFE=1)
  target_link_libraries(sqlite3_bundled PUBLIC Threads::Threads ${CMAKE_DL_LIBS})
  add_library(SQLite::SQLite3 ALIAS sqlite3_bundled)
endif()

# --- Official MAVLink v2 C headers (mounted as SYSTEM to keep -Werror strict on our code) ---
FetchContent_Declare(
  mavlink_c_v2
  URL https://github.com/mavlink/c_library_v2/archive/refs/heads/master.tar.gz
  DOWNLOAD_EXTRACT_TIMESTAMP TRUE
)
FetchContent_MakeAvailable(mavlink_c_v2)

add_library(mavlink_v2_headers INTERFACE)
target_include_directories(mavlink_v2_headers SYSTEM INTERFACE ${mavlink_c_v2_SOURCE_DIR})

# --- Pure C++20 Domain Library ---
add_library(
  edge_domain
  STATIC
    src/domain/backoff.cpp
    src/domain/store_policy.cpp
    src/domain/hmac_sha256.cpp
    src/domain/config_verifier.cpp
)
target_include_directories(edge_domain PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/src)
target_link_libraries(edge_domain PRIVATE edge_warnings)

# --- Durable SQLite WAL Store ---
add_library(
  edge_storage
  STATIC
    src/storage/sqlite_wal_store.cpp
)
target_include_directories(edge_storage PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/src)
target_link_libraries(
  edge_storage
  PUBLIC
    edge_domain
  PRIVATE
    edge_warnings
    SQLite::SQLite3
    Threads::Threads
)

# --- MAVLink 2 TCP Client ---
add_library(
  edge_mavlink
  STATIC
    src/mavlink/mavlink_tcp_client.cpp
)
target_include_directories(edge_mavlink PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/src)
target_link_libraries(
  edge_mavlink
  PRIVATE
    edge_warnings
    mavlink_v2_headers
    Threads::Threads
)

# --- Lightweight HTTP /healthz + Prometheus /metrics Server ---
add_library(
  edge_observability
  STATIC
    src/observability/metrics_server.cpp
)
target_include_directories(edge_observability PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/src)
target_link_libraries(
  edge_observability
  PUBLIC
    edge_mavlink
  PRIVATE
    edge_warnings
    Threads::Threads
)

# --- gRPC/Protobuf Uplink Client & edge-agent Executable ---
set(EDGE_GRPC_READY OFF)
if(EDGE_BUILD_GRPC)
  find_package(PkgConfig QUIET)
  find_program(PROTOC_BIN protoc)
  find_program(GRPC_CPP_PLUGIN_BIN grpc_cpp_plugin)
  if(PkgConfig_FOUND)
    pkg_check_modules(GRPCPP IMPORTED_TARGET grpc++ protobuf)
  endif()

  if(PROTOC_BIN AND GRPC_CPP_PLUGIN_BIN AND GRPCPP_FOUND)
    set(EDGE_GRPC_READY ON)
    set(PROTO_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/../proto")
    set(PROTO_FILE "${PROTO_ROOT}/uav_edge/v1/edge_link.proto")
    set(GEN_DIR "${CMAKE_CURRENT_BINARY_DIR}/generated")
    set(GEN_PB_CC "${GEN_DIR}/uav_edge/v1/edge_link.pb.cc")
    set(GEN_PB_H "${GEN_DIR}/uav_edge/v1/edge_link.pb.h")
    set(GEN_GRPC_CC "${GEN_DIR}/uav_edge/v1/edge_link.grpc.pb.cc")
    set(GEN_GRPC_H "${GEN_DIR}/uav_edge/v1/edge_link.grpc.pb.h")

    file(MAKE_DIRECTORY "${GEN_DIR}")
    add_custom_command(
      OUTPUT "${GEN_PB_CC}" "${GEN_PB_H}" "${GEN_GRPC_CC}" "${GEN_GRPC_H}"
      COMMAND "${PROTOC_BIN}"
        -I "${PROTO_ROOT}"
        --cpp_out="${GEN_DIR}"
        --grpc_out="${GEN_DIR}"
        --plugin=protoc-gen-grpc="${GRPC_CPP_PLUGIN_BIN}"
        "${PROTO_FILE}"
      DEPENDS "${PROTO_FILE}"
      COMMENT "Generating C++ Protobuf/gRPC stubs from edge_link.proto"
    )

    add_library(edge_proto STATIC "${GEN_PB_CC}" "${GEN_GRPC_CC}")
    target_include_directories(edge_proto SYSTEM PUBLIC "${GEN_DIR}")
    target_link_libraries(edge_proto PUBLIC PkgConfig::GRPCPP Threads::Threads)

    add_library(edge_rpc STATIC src/rpc/grpc_uplink_client.cpp)
    target_include_directories(edge_rpc PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/src)
    target_link_libraries(
      edge_rpc
      PUBLIC
        edge_domain
        edge_storage
        edge_mavlink
        edge_proto
      PRIVATE
        edge_warnings
        Threads::Threads
    )

    add_executable(edge-agent src/main.cpp)
    target_link_libraries(
      edge-agent
      PRIVATE
        edge_domain
        edge_storage
        edge_mavlink
        edge_observability
        edge_rpc
        edge_warnings
        Threads::Threads
    )
  else()
    message(
      STATUS
      "gRPC C++ toolchain not found (protoc/grpc_cpp_plugin/grpc++); skipping edge-agent binary. "
      "Install libgrpc++-dev protobuf-compiler-grpc libprotobuf-dev to enable."
    )
  endif()
endif()

if(EDGE_BUILD_TESTS)
  enable_testing()
  find_package(GTest QUIET)
  if(NOT GTest_FOUND)
    FetchContent_Declare(
      googletest
      URL https://github.com/google/googletest/archive/refs/tags/v1.15.2.tar.gz
      DOWNLOAD_EXTRACT_TIMESTAMP TRUE
    )
    set(INSTALL_GTEST OFF CACHE BOOL "" FORCE)
    set(BUILD_GMOCK OFF CACHE BOOL "" FORCE)
    FetchContent_MakeAvailable(googletest)
  endif()

  include(GoogleTest)

  add_executable(
    edge_domain_tests
      tests/backoff_test.cpp
      tests/store_policy_test.cpp
      tests/config_verifier_test.cpp
  )
  target_link_libraries(
    edge_domain_tests
    PRIVATE
      edge_domain
      edge_warnings
      GTest::gtest_main
  )
  gtest_discover_tests(edge_domain_tests)

  add_executable(
    edge_storage_tests
      tests/sqlite_wal_store_test.cpp
  )
  target_link_libraries(
    edge_storage_tests
    PRIVATE
      edge_storage
      edge_warnings
      GTest::gtest_main
  )
  gtest_discover_tests(edge_storage_tests)

  add_executable(
    edge_mavlink_tests
      tests/mavlink_tcp_client_test.cpp
  )
  target_link_libraries(
    edge_mavlink_tests
    PRIVATE
      edge_mavlink
      edge_warnings
      mavlink_v2_headers
      GTest::gtest_main
  )
  gtest_discover_tests(edge_mavlink_tests)

  add_executable(
    edge_observability_tests
      tests/metrics_server_test.cpp
  )
  target_link_libraries(
    edge_observability_tests
    PRIVATE
      edge_observability
      edge_warnings
      GTest::gtest_main
  )
  gtest_discover_tests(edge_observability_tests)

  add_executable(
    edge_bench
      tests/edge_bench.cpp
  )
  target_link_libraries(
    edge_bench
    PRIVATE
      edge_storage
      edge_mavlink
      edge_observability
      edge_warnings
      Threads::Threads
  )
endif()
