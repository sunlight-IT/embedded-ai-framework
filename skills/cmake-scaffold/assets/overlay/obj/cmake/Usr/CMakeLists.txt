# Own application layer for a CubeMX-based project.
# Copy to <project>/obj/cmake/Usr/CMakeLists.txt and adapt target/include/define details.
cmake_minimum_required(VERSION 3.22)

set(Usr_Root "${CMAKE_SOURCE_DIR}/../source")

add_library(usr OBJECT)
include("${CMAKE_CURRENT_LIST_DIR}/workbench_sources.cmake")

target_include_directories(usr PUBLIC
    "${Usr_Root}"
    # Add project include directories here, for example:
    # "${Usr_Root}/driver"
    # "${Usr_Root}/component"
)

target_compile_definitions(usr PRIVATE
    # Add project compile definitions here.
)

# Adjust or remove if the project does not provide the stm32cubemx target.
target_link_libraries(usr PUBLIC stm32cubemx)
