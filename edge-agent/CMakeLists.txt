cmake_minimum_required(VERSION 3.22)

project(
  uav_edge_agent
  VERSION 0.1.0
  DESCRIPTION "Process-separated C++20 UAV Edge Companion Agent"
  LANGUAGES CXX
)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

option(EDGE_ENABLE_SANITIZERS "Enable AddressSanitizer and UndefinedBehaviorSanitizer" OFF)
option(EDGE_BUILD_TESTS "Build GoogleTest unit tests" ON)

add_library(edge_warnings INTERFACE)
target_compile_options(
  edge_warnings
  INTERFACE
    -Wall
    -Wextra
    -Werror
    -Wpedantic
    -Wconversion
    -Wsign-conversion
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

if(EDGE_BUILD_TESTS)
  enable_testing()
  find_package(GTest QUIET)
  if(NOT GTest_FOUND)
    include(FetchContent)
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
endif()
