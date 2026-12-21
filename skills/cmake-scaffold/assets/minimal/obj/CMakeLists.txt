cmake_minimum_required(VERSION 3.22)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_EXPORT_COMPILE_COMMANDS TRUE)

if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE "Debug")
endif()

project(embedded_app C ASM)

add_executable(app)
target_sources(app PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/startup.c")
include(${CMAKE_CURRENT_LIST_DIR}/workbench_sources.cmake)

add_custom_command(TARGET app POST_BUILD
  COMMAND ${CMAKE_OBJCOPY} -O ihex $<TARGET_FILE:app> ${CMAKE_BINARY_DIR}/app.hex
  COMMAND ${CMAKE_OBJCOPY} -O binary $<TARGET_FILE:app> ${CMAKE_BINARY_DIR}/app.bin
  COMMENT "Generating HEX and BIN"
)
