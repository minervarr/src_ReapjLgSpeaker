cmake_minimum_required(VERSION 3.20)

project(xboom VERSION 0.1.0 LANGUAGES CXX)

include(GNUInstallDirs)
include(CheckCXXSourceCompiles)
include(CMakePackageConfigHelpers)

option(BUILD_SHARED_LIBS "Build shared libraries" OFF)
option(XBOOM_SANITIZE "Build with AddressSanitizer and UndefinedBehaviorSanitizer" OFF)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

find_package(Threads REQUIRED)

if(XBOOM_SANITIZE)
  add_compile_options(-fsanitize=address,undefined -fno-omit-frame-pointer)
  add_link_options(-fsanitize=address,undefined)
endif()

function(xboom_apply_warnings target)
  if(MSVC)
    target_compile_options(${target} PRIVATE /W4)
  else()
    target_compile_options(${target} PRIVATE
      -Wall
      -Wextra
      -Wpedantic
      -Wshadow
      -Wnon-virtual-dtor
    )
  endif()
endfunction()

add_library(xboom_core
  src/types.cpp
  src/frame.cpp
  src/atlas.cpp
  src/classify.cpp
  src/session.cpp
  src/runner.cpp
  src/commands.cpp
  src/devices.cpp
)
add_library(xboom::core ALIAS xboom_core)
set_target_properties(xboom_core PROPERTIES
  EXPORT_NAME core
  VERSION ${PROJECT_VERSION}
  SOVERSION 0
  POSITION_INDEPENDENT_CODE ON)

target_compile_features(xboom_core PUBLIC cxx_std_17)
target_include_directories(xboom_core
  PUBLIC
    $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
    $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>
)
target_link_libraries(xboom_core PUBLIC Threads::Threads)
xboom_apply_warnings(xboom_core)

# Portable C ABI (xboom/c_api.h) plus the attach point for platform links
# (xboom/c_api_link.hpp). An OBJECT library, so a platform repository can fold
# the objects into its own shared library with a version script.
add_library(xboom_c OBJECT src/c_api.cpp)
add_library(xboom::c ALIAS xboom_c)
set_target_properties(xboom_c PROPERTIES POSITION_INDEPENDENT_CODE ON)
target_link_libraries(xboom_c PUBLIC xboom_core)
xboom_apply_warnings(xboom_c)

install(TARGETS xboom_core
  EXPORT xboomTargets
  ARCHIVE DESTINATION ${CMAKE_INSTALL_LIBDIR}
  LIBRARY DESTINATION ${CMAKE_INSTALL_LIBDIR}
  RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR}
  INCLUDES DESTINATION ${CMAKE_INSTALL_INCLUDEDIR}
)

install(DIRECTORY include/ DESTINATION ${CMAKE_INSTALL_INCLUDEDIR})

install(EXPORT xboomTargets
  FILE xboomTargets.cmake
  NAMESPACE xboom::
  DESTINATION ${CMAKE_INSTALL_LIBDIR}/cmake/xboom
)

configure_package_config_file(
  cmake/xboomConfig.cmake.in
  ${CMAKE_CURRENT_BINARY_DIR}/xboomConfig.cmake
  INSTALL_DESTINATION ${CMAKE_INSTALL_LIBDIR}/cmake/xboom
)

write_basic_package_version_file(
  ${CMAKE_CURRENT_BINARY_DIR}/xboomConfigVersion.cmake
  VERSION ${PROJECT_VERSION}
  COMPATIBILITY SameMajorVersion
)

install(FILES
  ${CMAKE_CURRENT_BINARY_DIR}/xboomConfig.cmake
  ${CMAKE_CURRENT_BINARY_DIR}/xboomConfigVersion.cmake
  DESTINATION ${CMAKE_INSTALL_LIBDIR}/cmake/xboom
)
