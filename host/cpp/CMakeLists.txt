cmake_minimum_required(VERSION 3.18)
project(pluto_stream LANGUAGES CXX)
find_package(Python 3.11 COMPONENTS Interpreter Development.Module REQUIRED)
execute_process(COMMAND "${Python_EXECUTABLE}" -m pybind11 --cmakedir
                OUTPUT_VARIABLE pybind11_DIR OUTPUT_STRIP_TRAILING_WHITESPACE)
find_package(pybind11 CONFIG REQUIRED)
pybind11_add_module(_stream stream.cpp)
target_compile_features(_stream PRIVATE cxx_std_17)
target_compile_options(_stream PRIVATE -Wall -Wextra -Wpedantic)
set_target_properties(_stream PROPERTIES LIBRARY_OUTPUT_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/../pluto_channelizer")

find_package(Threads REQUIRED)
target_link_libraries(_stream PRIVATE Threads::Threads)
