cmake_minimum_required(VERSION 3.22)
project(navox_native LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

find_package(PkgConfig REQUIRED)
find_package(Qt6 REQUIRED COMPONENTS Core Gui DBus WaylandClient)
find_package(LayerShellQt REQUIRED)
find_package(KF6WindowSystem REQUIRED)

pkg_check_modules(WEBRTC_APM REQUIRED IMPORTED_TARGET webrtc-audio-processing-1)
pkg_check_modules(RNNOISE REQUIRED IMPORTED_TARGET rnnoise)
pkg_check_modules(TESSERACT REQUIRED IMPORTED_TARGET tesseract lept)
pkg_check_modules(PULSE_SIMPLE REQUIRED IMPORTED_TARGET libpulse-simple)
pkg_check_modules(EVDEV REQUIRED IMPORTED_TARGET libevdev)
pkg_check_modules(ATSPI2 REQUIRED IMPORTED_TARGET atspi-2)
pkg_check_modules(SQLITE3 REQUIRED IMPORTED_TARGET sqlite3)

set(SHERPA_CAPI_INCLUDE_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../.venv/lib/python3.14/site-packages/sherpa_onnx/include")

add_library(navox_native SHARED
    src/layer_shell.cpp
    src/screen_vision.cpp
    src/audio_dsp.cpp
    src/input_native.cpp
    src/desktop_events.cpp
    src/wake_engine.cpp
    src/visual_native.cpp
    src/spotlight_index.cpp
    src/sys_native.cpp
)

target_include_directories(navox_native
    PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/include
    PRIVATE
        ${SHERPA_CAPI_INCLUDE_DIR}
)

target_link_libraries(navox_native
    PRIVATE
        Qt6::Core
        Qt6::Gui
        Qt6::DBus
        Qt6::WaylandClient
        LayerShellQt::Interface
        KF6::WindowSystem
        PkgConfig::WEBRTC_APM
        PkgConfig::RNNOISE
        PkgConfig::TESSERACT
        PkgConfig::PULSE_SIMPLE
        PkgConfig::EVDEV
        PkgConfig::ATSPI2
        PkgConfig::SQLITE3
        dl
)

target_compile_options(navox_native PRIVATE -O3 -Wall -Wextra -Wno-unused-parameter)
set_target_properties(navox_native PROPERTIES
    OUTPUT_NAME "navox_native"
    LIBRARY_OUTPUT_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}"
)
