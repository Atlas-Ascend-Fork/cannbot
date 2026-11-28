cmake_minimum_required(VERSION 3.18)
project(epair_cpp_demo CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# TorchDelegate 安装目录 (TORCH_DELEGATE_ROOT)
set(TorchDelegate_ROOT_DIR "" CACHE PATH "Path to the TorchDelegate install directory")
if(DEFINED ENV{TORCH_DELEGATE_ROOT})
    set(TorchDelegate_ROOT_DIR $ENV{TORCH_DELEGATE_ROOT})
endif()
if(TorchDelegate_ROOT_DIR STREQUAL "")
    message(FATAL_ERROR "TorchDelegate_ROOT_DIR not specified. Use -DTorchDelegate_ROOT_DIR=... or TORCH_DELEGATE_ROOT env")
endif()
list(APPEND CMAKE_PREFIX_PATH "${TorchDelegate_ROOT_DIR}")
find_package(TorchDelegate REQUIRED)

# CANN 安装目录 (ASCEND_HOME_PATH)
set(CANN_ROOT "" CACHE PATH "Path to CANN installation (ASCEND_HOME_PATH)")
if(CANN_ROOT STREQUAL "" AND DEFINED ENV{ASCEND_HOME_PATH})
    set(CANN_ROOT $ENV{ASCEND_HOME_PATH})
endif()
if(CANN_ROOT STREQUAL "")
    message(FATAL_ERROR "CANN_ROOT not specified. Use -DCANN_ROOT=... or ASCEND_HOME_PATH env")
endif()

# libtorch 库目录: 仅用于链接器解析 torch_delegate_backend.so 的传递依赖
set(TORCH_PKG_DIR "" CACHE PATH "Path to Python torch package directory")
if(TORCH_PKG_DIR STREQUAL "" AND DEFINED ENV{TORCH_PKG_DIR})
    set(TORCH_PKG_DIR $ENV{TORCH_PKG_DIR})
endif()
if(TORCH_PKG_DIR STREQUAL "")
    message(FATAL_ERROR "TORCH_PKG_DIR not specified. Use -DTORCH_PKG_DIR=... or TORCH_PKG_DIR env")
endif()

set(TORCH_LIB_PATH "${TORCH_PKG_DIR}/lib")
get_filename_component(_TORCH_PARENT_DIR "${TORCH_PKG_DIR}" DIRECTORY)
set(TORCH_LINK_DIRS "${TORCH_LIB_PATH}")
set(_TORCH_EXTERNAL_LIBS "${_TORCH_PARENT_DIR}/torch.libs")
if(EXISTS "${_TORCH_EXTERNAL_LIBS}")
    list(APPEND TORCH_LINK_DIRS "${_TORCH_EXTERNAL_LIBS}")
endif()

# Ascend NPU driver 库目录: libascend_dump.so / libruntime.so 依赖 driver 符号
# (halHdc*/drv*), 链接期需在搜索路径中提供 libascend_hal.so 才能解析
set(DRIVER_LIB_DIR "" CACHE PATH "Path to Ascend NPU driver libraries")
if(DRIVER_LIB_DIR STREQUAL "" AND DEFINED ENV{NPU_DRIVER_PATH})
    set(DRIVER_LIB_DIR $ENV{NPU_DRIVER_PATH})
endif()
if(DRIVER_LIB_DIR STREQUAL "")
    set(DRIVER_LIB_DIR "/usr/local/Ascend/driver/lib64/driver")
endif()

add_executable(epair_cpp_demo main.cpp)

target_include_directories(epair_cpp_demo PRIVATE
    ${CANN_ROOT}/include
)

target_link_directories(epair_cpp_demo PRIVATE
    ${CANN_ROOT}/lib64
    ${TORCH_LINK_DIRS}
    ${DRIVER_LIB_DIR}
)

foreach(_torch_link_dir IN LISTS TORCH_LINK_DIRS)
    target_link_options(epair_cpp_demo PRIVATE "LINKER:-rpath-link,${_torch_link_dir}")
endforeach()
target_link_options(epair_cpp_demo PRIVATE "LINKER:-rpath-link,${DRIVER_LIB_DIR}")

target_link_libraries(epair_cpp_demo PRIVATE
    TorchDelegate::torch_delegate_backend
    ge_runner_v2
    ge_common
    ge_compiler
    graph
    graph_base
    metadef
    acl_rt
    runtime
    profapi
    ascend_hal
)
