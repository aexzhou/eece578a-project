cmake_minimum_required(VERSION 3.20)
project(IndirectPrefetch CXX)

# Point at your LLVM build:  -DLLVM_DIR=$LLVM_BIN/../lib/cmake/llvm
find_package(LLVM REQUIRED CONFIG)
message(STATUS "LLVM ${LLVM_PACKAGE_VERSION} from ${LLVM_DIR}")

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
include_directories(SYSTEM ${LLVM_INCLUDE_DIRS})
separate_arguments(LLVM_DEFS NATIVE_COMMAND ${LLVM_DEFINITIONS})
add_definitions(${LLVM_DEFS})
if(NOT LLVM_ENABLE_RTTI)
  set(CMAKE_CXX_FLAGS "${CMAKE_CXX_FLAGS} -fno-rtti")
endif()

# Builds IndirectPrefetch.so (Linux) / IndirectPrefetch.dylib (macOS)
add_library(IndirectPrefetch MODULE IndirectPrefetch.cpp)
set_target_properties(IndirectPrefetch PROPERTIES PREFIX "")
if(APPLE)
  target_link_options(IndirectPrefetch PRIVATE -undefined dynamic_lookup)
endif()
