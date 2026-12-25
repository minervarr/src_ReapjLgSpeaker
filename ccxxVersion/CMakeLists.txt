cmake_minimum_required(VERSION 3.20)

project(xboom VERSION 0.1.0 LANGUAGES CXX)

include(GNUInstallDirs)
include(CheckCXXSourceCompiles)
include(CMakePackageConfigHelpers)
include(CTest)

option(BUILD_SHARED_LIBS "Build shared libraries" OFF)
option(XBOOM_PLATFORM_LINUX "Build the Linux/BlueZ platform layer" ON)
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
)
add_library(xboom::core ALIAS xboom_core)
set_target_properties(xboom_core PROPERTIES
  EXPORT_NAME core
  VERSION ${PROJECT_VERSION}
  SOVERSION 0)

target_compile_features(xboom_core PUBLIC cxx_std_17)
target_include_directories(xboom_core
  PUBLIC
    $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/include>
    $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>
)
target_link_libraries(xboom_core PUBLIC Threads::Threads)
xboom_apply_warnings(xboom_core)

if(XBOOM_PLATFORM_LINUX AND CMAKE_SYSTEM_NAME STREQUAL "Linux")
  # rfcomm.h is not self-contained: it expects bluetooth.h and the fixed-width
  # integer types to be visible first. Check the combination the platform
  # source actually uses.
  check_cxx_source_compiles("
    #include <cstdint>
    #include <bluetooth/bluetooth.h>
    #include <bluetooth/rfcomm.h>
    int main() { return 0; }
  " XBOOM_HAVE_BLUEZ_RFCOMM)
  if(XBOOM_HAVE_BLUEZ_RFCOMM)
    add_library(xboom_platform_linux
      platform/linux/src/rfcomm.cpp
    )
    add_library(xboom::platform_linux ALIAS xboom_platform_linux)
    set_target_properties(xboom_platform_linux PROPERTIES
      EXPORT_NAME platform_linux
      VERSION ${PROJECT_VERSION}
      SOVERSION 0)

    target_compile_features(xboom_platform_linux PUBLIC cxx_std_17)
    target_include_directories(xboom_platform_linux
      PUBLIC
        $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/platform/linux/include>
        $<INSTALL_INTERFACE:${CMAKE_INSTALL_INCLUDEDIR}>
    )
    target_link_libraries(xboom_platform_linux PUBLIC xboom_core)
    xboom_apply_warnings(xboom_platform_linux)
  else()
    message(WARNING
      "BlueZ headers (bluetooth/rfcomm.h) not found; "
      "xboom_platform_linux will not be built")
  endif()
endif()

install(TARGETS xboom_core
  EXPORT xboomTargets
  ARCHIVE DESTINATION ${CMAKE_INSTALL_LIBDIR}
  LIBRARY DESTINATION ${CMAKE_INSTALL_LIBDIR}
  RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR}
  INCLUDES DESTINATION ${CMAKE_INSTALL_INCLUDEDIR}
)

if(TARGET xboom_platform_linux)
  install(TARGETS xboom_platform_linux
    EXPORT xboomTargets
    ARCHIVE DESTINATION ${CMAKE_INSTALL_LIBDIR}
    LIBRARY DESTINATION ${CMAKE_INSTALL_LIBDIR}
    RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR}
    INCLUDES DESTINATION ${CMAKE_INSTALL_INCLUDEDIR}
  )
endif()

install(DIRECTORY include/ DESTINATION ${CMAKE_INSTALL_INCLUDEDIR})
if(TARGET xboom_platform_linux)
  install(DIRECTORY platform/linux/include/
          DESTINATION ${CMAKE_INSTALL_INCLUDEDIR})
endif()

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
