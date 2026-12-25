cmake_minimum_required(VERSION 3.20)

project(xboom_gtk VERSION 0.1.0 LANGUAGES CXX)

# The GTK application is a separate deliverable. It consumes the sibling
# xboom core without adding Python, GTK or CLI concerns to that tree.
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

set(XBOOM_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(XBOOM_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
set(XBOOM_PLATFORM_LINUX ON CACHE BOOL "" FORCE)
set(XBOOM_SANITIZE OFF CACHE BOOL "" FORCE)

# Release hardening. The point of the release profile is a shipped binary, not
# a debug one: keep stack protection and a fully resolved GOT.
option(XBOOM_RELEASE_HARDENING
  "Add stack protection and RELRO/NOW to Release builds" ON)
if(XBOOM_RELEASE_HARDENING AND CMAKE_BUILD_TYPE STREQUAL "Release")
  add_compile_options(-fstack-protector-strong -fstack-clash-protection)
  add_link_options(-Wl,-z,relro -Wl,-z,now)
endif()

add_subdirectory(${CMAKE_CURRENT_SOURCE_DIR}/../ccxxVersion
                 ${CMAKE_CURRENT_BINARY_DIR}/ccxxVersion)

if(NOT TARGET xboom_platform_linux)
  message(FATAL_ERROR
    "BlueZ headers (bluetooth/rfcomm.h) are required for the GTK client")
endif()

add_library(xboom_ffi SHARED native/xboom_ffi.cpp)
target_include_directories(xboom_ffi PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/native)
target_link_libraries(xboom_ffi PRIVATE
  xboom::core
  xboom::platform_linux
)
target_compile_options(xboom_ffi PRIVATE
  -Wall
  -Wextra
  -Wpedantic
  -Wshadow
  -Wnon-virtual-dtor
)
set_target_properties(xboom_ffi PROPERTIES
  OUTPUT_NAME xboom_ffi
  LIBRARY_OUTPUT_DIRECTORY ${CMAKE_CURRENT_BINARY_DIR}/lib
)
target_link_options(xboom_ffi PRIVATE
  "-Wl,--version-script=${CMAKE_CURRENT_SOURCE_DIR}/native/xboom_ffi.map"
)

# Cross-module optimisation for a shipped build. The core is static, so every
# object that enters the facade has to be compiled for LTO to gain anything.
include(CheckIPOSupported)
check_ipo_supported(RESULT XBOOM_IPO_SUPPORTED OUTPUT XBOOM_IPO_ERROR)
if(CMAKE_BUILD_TYPE STREQUAL "Release" AND XBOOM_IPO_SUPPORTED)
  foreach(target xboom_core xboom_platform_linux xboom_ffi)
    set_property(TARGET ${target}
      PROPERTY INTERPROCEDURAL_OPTIMIZATION_RELEASE TRUE)
  endforeach()
elseif(CMAKE_BUILD_TYPE STREQUAL "Release")
  message(STATUS "LTO unavailable, building without it: ${XBOOM_IPO_ERROR}")
endif()
