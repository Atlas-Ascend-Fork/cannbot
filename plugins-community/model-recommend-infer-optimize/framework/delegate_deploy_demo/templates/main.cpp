/**
 * EpairModelLoader 加载与执行示例（通用模板）
 *
 * 流程:
 *   1. GEInitializeV2 初始化 GE
 *   2. td::EpairModelLoader 加载 model.epair (解析归档 + 构建 GE Graph, 权重烘焙进 Const 节点)
 *   3. 按 kInputSpecs 中各输入的 shape/dtype 生成随机数据, 拷贝到 Device
 *      （或经 --input_dir 加载真实输入单文件包, 由 tools/export_inputs_bin.py 导出）
 *   4. CompileAndLoad + RunModelWithStreamAsync 异步执行
 *   5. 输出各结果张量 (前若干个元素), 释放资源
 *
 * 输入签名来源: epair 归档 ep_json 中 signature.input_specs
 * 里 kind=user_input 的条目, 顺序即 GE Data 节点的 user_input_index。
 * 用 tools/extract_specs.py 从你的 pt2 提取生成, 替换下方 kInputSpecs 示例。
 * buffer/parameter/tensor_constant 输入均由 EpairModelLoader
 * 从归档加载, 不需要运行时喂入。
 *
 * 注意: 下方 kInputSpecs 仅为示例占位, 直接编译运行会因与实际模型签名不符而失败。
 * 随机数据喂入是否安全取决于模型语义（索引类输入需来源合法）,
 * 建议一律通过 --input_dir 使用真实输入包。
 *
 * 参考: torch-delegate/examples/export_and_load_example/main.cpp
 */

#include "ge/ge_api_v2.h"
#include "graph/graph.h"
#include "torch_delegate/epair_model_loader.h"
#include "acl/acl_rt.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <map>
#include <numeric>
#include <random>
#include <sstream>
#include <string>
#include <vector>

namespace {

const char* kSep = "========================================";
constexpr int kTotalStages = 5;

void PrintStage(int idx, int total, const std::string& name)
{
    std::cout << "\n" << kSep << "\n [" << idx << "/" << total << "] " << name << "\n" << kSep << std::endl;
}

std::string Join(const std::vector<int64_t>& v, const std::string& sep)
{
    std::stringstream ss;
    for (size_t i = 0; i < v.size(); ++i) {
        if (i > 0)
            ss << sep;
        ss << v[i];
    }
    return ss.str();
}

// ---- 命令行参数 ----

struct Args {
    std::string epair_path;
    bool profiling = false;
    std::string profiling_output = "profiling_output";
    bool autofuse = false;
    std::string autofuse_passes = "reduce,concat,transpose,gather,split,slice,matmul";
    bool jit2 = false; // --jit2: experimental_enable_jit_executor_v2, 可与 --autofuse 组合
    int warmup = 3;
    int iters = 10;
    std::string device = "0"; // NPU 卡号
    std::string input_dir;    // 指定输入文件 (单个 .bin); 空 = 随机输入
    bool dump_graph = false;  // 导出 GE 图 (PRINT_MODEL/DUMP_GE_GRAPH/DUMP_GRAPH_LEVEL)
    std::string dump_graph_dir = "dump_graph";
};

void PrintUsage(const char* prog)
{
    std::cout << "Usage: " << prog << " <model.epair> [options]\n"
              << "Options:\n"
              << "  --profiling              开启 profiling (设置 PROFILING_MODE/PROFILING_OPTIONS)\n"
              << "  --profiling-output DIR   profiling 输出目录 (默认: profiling_output)\n"
              << "  --autofuse               开启 GE 自动融合 (设置 AUTOFUSE_FLAGS)\n"
              << "  --autofuse-passes LIST   自动融合 pass 列表, 逗号分隔\n"
              << "                           (默认: reduce,concat,transpose,gather,split,slice)\n"
              << "  --jit2                   开启 experimental_enable_jit_executor_v2,\n"
              << "                           可与 --autofuse 组合或单独使用\n"
              << "  --warmup N               预热迭代次数 (默认: 3)\n"
              << "  --iters N                计时迭代次数 (默认: 10)\n"
              << "  --device N               NPU 卡号 (默认: 0)\n"
              << "  --input_dir FILE         指定输入文件 (单个 .bin, 由 export_inputs_bin.py 导出);\n"
              << "                           不指定则用随机输入 (seed=42)\n"
              << "  --dump_graph [DIR]       导出 GE 图 (默认目录: dump_graph);\n"
              << "                           当前 GE 版本不读取 DUMP_GRAPH_PATH, 文件固定落进程 cwd;\n"
              << "                           经 run.sh 启动时会 cd 到 DIR 运行, dump 文件即落 DIR\n"
              << "  -h, --help               显示帮助\n";
}

// 简单取值型选项: --flag 或 --flag VALUE
bool TryParseValueOption(const std::string& a, int& i, int argc, char* argv[], Args& args)
{
    if (a == "--profiling") {
        args.profiling = true;
    } else if (a == "--profiling-output" && i + 1 < argc) {
        args.profiling_output = argv[++i];
    } else if (a == "--autofuse") {
        args.autofuse = true;
    } else if (a == "--autofuse-passes" && i + 1 < argc) {
        args.autofuse_passes = argv[++i];
    } else if (a == "--jit2") {
        args.jit2 = true;
    } else if (a == "--warmup" && i + 1 < argc) {
        args.warmup = std::atoi(argv[++i]);
    } else if (a == "--iters" && i + 1 < argc) {
        args.iters = std::atoi(argv[++i]);
    } else {
        return false;
    }
    return true;
}

// 前缀型选项: --flag=VALUE 或 --flag VALUE
bool TryParsePrefixOption(const std::string& a, int& i, int argc, char* argv[], Args& args)
{
    auto value_of = [&](const std::string& flag) -> std::string {
        if (a.size() > flag.size() && a[flag.size()] == '=')
            return a.substr(flag.size() + 1);
        if (a.size() == flag.size() && i + 1 < argc && argv[i + 1][0] != '-')
            return argv[++i];
        return "";
    };
    if (a.rfind("--device", 0) == 0) {
        std::string v = value_of("--device");
        if (!v.empty())
            args.device = v;
    } else if (a.rfind("--input_dir", 0) == 0) {
        std::string v = value_of("--input_dir");
        if (!v.empty())
            args.input_dir = v;
    } else if (a.rfind("--dump_graph", 0) == 0) {
        args.dump_graph = true;
        std::string v = value_of("--dump_graph");
        if (!v.empty())
            args.dump_graph_dir = v;
    } else {
        return false;
    }
    return true;
}

bool ParseArgs(int argc, char* argv[], Args& args)
{
    if (argc < 2)
        return false;
    // -h/--help 在任意位置都优先处理
    for (int i = 1; i < argc; ++i) {
        if (std::string(argv[i]) == "-h" || std::string(argv[i]) == "--help") {
            PrintUsage(argv[0]);
            std::exit(0);
        }
    }
    args.epair_path = argv[1];
    for (int i = 2; i < argc; ++i) {
        std::string a = argv[i];
        if (TryParseValueOption(a, i, argc, argv, args))
            continue;
        if (TryParsePrefixOption(a, i, argc, argv, args))
            continue;
        std::cerr << "[WARN] 未知参数: " << a << std::endl;
    }
    if (args.warmup < 0)
        args.warmup = 0;
    if (args.iters < 1)
        args.iters = 1;
    return true;
}

// ---- 模型输入签名 (name, dtype, shape), 顺序必须与 GE Data 节点 index 一致 ----
// 以下两条仅为示例占位, 请用 tools/extract_specs.py 从你的 pt2 提取后替换。

enum class DType {
    FLOAT32,
    INT64,
    BOOL
};

struct InputSpec {
    const char* name;
    DType dtype;
    std::vector<int64_t> shape;
};

const InputSpec kInputSpecs[] = {
    {"example_input_0", DType::FLOAT32, {1, 128}},
    {"example_input_1", DType::INT64, {1}},
};

ge::DataType ToGeDtype(DType d)
{
    switch (d) {
        case DType::FLOAT32:
            return ge::DT_FLOAT;
        case DType::INT64:
            return ge::DT_INT64;
        case DType::BOOL:
            return ge::DT_BOOL;
    }
    return ge::DT_UNDEFINED;
}

size_t DtypeSize(DType d)
{
    switch (d) {
        case DType::FLOAT32:
            return 4;
        case DType::INT64:
            return 8;
        case DType::BOOL:
            return 1;
    }
    return 0;
}

// ---- 随机数据填充 ----

size_t NumElements(const std::vector<int64_t>& shape)
{
    size_t count = 1;
    for (int64_t d : shape)
        count *= static_cast<size_t>(d);
    return count;
}

void FillRandom(const InputSpec& spec, std::vector<char>& buf, std::mt19937& rng)
{
    size_t count = NumElements(spec.shape);

    switch (spec.dtype) {
        case DType::FLOAT32: {
            std::uniform_real_distribution<float> dist(-1.0f, 1.0f);
            float* p = reinterpret_cast<float*>(buf.data());
            for (size_t i = 0; i < count; ++i)
                p[i] = dist(rng);
            break;
        }
        case DType::INT64: {
            std::uniform_int_distribution<int64_t> dist(0, 4095);
            int64_t* p = reinterpret_cast<int64_t*>(buf.data());
            for (size_t i = 0; i < count; ++i)
                p[i] = dist(rng);
            break;
        }
        case DType::BOOL: {
            std::uniform_int_distribution<int> dist(0, 1);
            for (size_t i = 0; i < count; ++i)
                buf[i] = static_cast<char>(dist(rng));
            break;
        }
    }
}

// ---- 指定输入加载 (--input_dir 指定单文件, 缺省回落随机输入) ----
// 文件格式 (由 export_inputs_bin.py 导出): 逐条记录顺序拼接
//   [uint32 name_len][name 字节][uint32 data_len][data 字节]
// 按名字索引, 与 kInputSpecs 顺序无关; 多余记录被忽略。

bool LoadRealInputs(const std::string& path, std::map<std::string, std::vector<char>>& inputs)
{
    std::ifstream f(path, std::ios::binary);
    if (!f) {
        std::cerr << "[FAIL] 打不开指定输入文件: " << path << std::endl;
        return false;
    }
    uint32_t name_len = 0, data_len = 0;
    while (f.read(reinterpret_cast<char*>(&name_len), sizeof(name_len))) {
        std::string name(name_len, '\0');
        f.read(name.data(), static_cast<std::streamsize>(name_len));
        f.read(reinterpret_cast<char*>(&data_len), sizeof(data_len));
        std::vector<char> data(data_len);
        f.read(data.data(), static_cast<std::streamsize>(data_len));
        if (!f) {
            std::cerr << "[FAIL] 指定输入文件损坏 (记录截断): " << path << std::endl;
            return false;
        }
        inputs[name] = std::move(data);
    }
    return true;
}

// ---- 构建输入 (H2D 拷贝, 数据放 Device 侧, 匹配 RunModelWithStreamAsync 契约) ----

// 单个输入的 host 数据: 指定输入取自 real_inputs, 否则随机填充
bool FillHostBuf(const InputSpec& spec, std::vector<char>& host_buf, std::mt19937& rng,
                 const std::map<std::string, std::vector<char>>& real_inputs)
{
    size_t count = NumElements(spec.shape);
    size_t bytes = count * DtypeSize(spec.dtype);

    auto it = real_inputs.find(spec.name);
    if (!real_inputs.empty()) {
        if (it == real_inputs.end()) {
            std::cerr << "[FAIL] 指定输入文件缺少: " << spec.name << std::endl;
            return false;
        }
        if (it->second.size() != bytes) {
            std::cerr << "[FAIL] " << spec.name << " 大小不符: 期望 " << bytes << " 字节, 实为 " << it->second.size()
                      << std::endl;
            return false;
        }
        std::copy(it->second.begin(), it->second.end(), host_buf.begin());
    } else {
        FillRandom(spec, host_buf, rng);
    }
    return true;
}

gert::Tensor MakeDeviceTensor(const InputSpec& spec, void* dev_addr)
{
    gert::StorageShape shape;
    for (int64_t d : spec.shape) {
        shape.MutableOriginShape().AppendDim(d);
        shape.MutableStorageShape().AppendDim(d);
    }
    size_t count = NumElements(spec.shape);

    gert::Tensor tensor;
    tensor.GetShape() = shape;
    tensor.MutableFormat() = gert::StorageFormat(ge::FORMAT_ND, ge::FORMAT_ND, {});
    tensor.SetDataType(ToGeDtype(spec.dtype));
    gert::TensorData data(dev_addr, nullptr, count * DtypeSize(spec.dtype), gert::kOnDeviceHbm);
    tensor.SetData(std::move(data));
    return tensor;
}

bool BuildOneInput(const InputSpec& spec, std::mt19937& rng,
                   const std::map<std::string, std::vector<char>>& real_inputs, std::vector<void*>& device_ptrs,
                   std::vector<gert::Tensor>& inputs)
{
    size_t count = NumElements(spec.shape);
    size_t bytes = count * DtypeSize(spec.dtype);

    std::vector<char> host_buf(bytes);
    if (!FillHostBuf(spec, host_buf, rng, real_inputs))
        return false;

    void* dev_addr = nullptr;
    if (aclrtMalloc(&dev_addr, bytes, ACL_MEM_MALLOC_HUGE_FIRST) != ACL_SUCCESS) {
        std::cerr << "[FAIL] aclrtMalloc failed for " << spec.name << std::endl;
        return false;
    }
    if (aclrtMemcpy(dev_addr, bytes, host_buf.data(), bytes, ACL_MEMCPY_HOST_TO_DEVICE) != ACL_SUCCESS) {
        std::cerr << "[FAIL] aclrtMemcpy failed for " << spec.name << std::endl;
        return false;
    }
    device_ptrs.push_back(dev_addr);

    inputs.push_back(MakeDeviceTensor(spec, dev_addr));
    const char* dt_name = spec.dtype == DType::FLOAT32 ? "float32" : spec.dtype == DType::INT64 ? "int64" : "bool";
    std::cout << "  input[" << inputs.size() - 1 << "] " << spec.name << "  " << dt_name << "  shape=["
              << Join(spec.shape, ", ") << "]" << std::endl;
    return true;
}

std::vector<gert::Tensor> BuildRandomInputs(const std::string& input_dir, std::vector<void*>& device_ptrs)
{
    const bool use_real = !input_dir.empty();
    std::map<std::string, std::vector<char>> real_inputs;
    if (use_real && !LoadRealInputs(input_dir, real_inputs))
        return {};
    std::cout << "  输入: " << (use_real ? ("指定输入 (" + input_dir + ")") : "随机输入 (seed=42)") << std::endl;
    std::mt19937 rng(42);
    std::vector<gert::Tensor> inputs;
    inputs.reserve(sizeof(kInputSpecs) / sizeof(kInputSpecs[0]));

    for (const auto& spec : kInputSpecs) {
        if (!BuildOneInput(spec, rng, real_inputs, device_ptrs, inputs))
            return {};
    }
    return inputs;
}

// ---- 输出打印 ----

// 输出全量落盘到 output/ 目录, 供离线对拍 (GE vs pt2 eager)
void DumpOutputFile(const std::vector<char>& host, size_t index, size_t bytes)
{
    std::filesystem::create_directories("output");
    std::ostringstream oss;
    oss << "output/output_" << index << ".bin";
    std::ofstream of(oss.str(), std::ios::binary);
    if (of) {
        of.write(host.data(), static_cast<std::streamsize>(bytes));
        std::cout << "    dumped: " << oss.str() << " (" << bytes << " bytes)" << std::endl;
    } else {
        std::cout << "    [WARN] 落盘失败: " << oss.str() << std::endl;
    }
}

void PrintOutputHead(const std::vector<char>& host, ge::DataType dt, size_t count)
{
    size_t n = std::min(count, size_t(8));
    std::cout << "    data(head): [";
    for (size_t i = 0; i < n; ++i) {
        if (i > 0)
            std::cout << ", ";
        if (dt == ge::DT_INT64) {
            std::cout << reinterpret_cast<const int64_t*>(host.data())[i];
        } else if (dt == ge::DT_BOOL) {
            std::cout << static_cast<int>(reinterpret_cast<const uint8_t*>(host.data())[i]);
        } else {
            std::cout << reinterpret_cast<const float*>(host.data())[i];
        }
    }
    if (count > n)
        std::cout << ", ...";
    std::cout << "]" << std::endl;
}

void PrintOutput(const gert::Tensor& tensor, size_t index)
{
    auto shape = tensor.GetStorageShape();
    std::vector<int64_t> dims;
    size_t count = 1;
    for (size_t i = 0; i < shape.GetDimNum(); ++i) {
        dims.push_back(shape.GetDim(i));
        count *= static_cast<size_t>(shape.GetDim(i));
    }

    ge::DataType dt = tensor.GetDataType();
    // GE: DT_FLOAT=0, DT_INT64=9, DT_BOOL=12
    size_t elem_size = (dt == ge::DT_INT64) ? 8 : (dt == ge::DT_BOOL) ? 1 : 4;
    if (count == 0)
        count = tensor.GetSize() / elem_size; // scalar 回退
    size_t bytes = count * elem_size;

    std::cout << "  output[" << index << "]  shape=[" << Join(dims, ", ") << "]  dtype=" << static_cast<int>(dt)
              << "  elems=" << count << std::endl;

    if (tensor.GetAddr() == nullptr || bytes == 0) {
        std::cout << "    data: <empty>" << std::endl;
        return;
    }

    std::vector<char> host(bytes);
    if (aclrtMemcpy(host.data(), host.size(), tensor.GetAddr(), bytes, ACL_MEMCPY_DEVICE_TO_HOST) != ACL_SUCCESS) {
        std::cout << "    data: <D2H failed>" << std::endl;
        return;
    }

    DumpOutputFile(host, index, bytes);
    PrintOutputHead(host, dt, count);
}

// ---- 性能统计 ----

double Percentile(std::vector<double> v, double p)
{
    if (v.empty())
        return 0.0;
    std::sort(v.begin(), v.end());
    double idx = (p / 100.0) * static_cast<double>(v.size() - 1);
    size_t lo = static_cast<size_t>(std::floor(idx));
    size_t hi = static_cast<size_t>(std::ceil(idx));
    if (lo == hi)
        return v[lo];
    double frac = idx - static_cast<double>(lo);
    return v[lo] * (1.0 - frac) + v[hi] * frac;
}

void PrintPerfSummary(const std::vector<double>& times_ms, int warmup)
{
    if (times_ms.empty())
        return;
    double sum = std::accumulate(times_ms.begin(), times_ms.end(), 0.0);
    double avg = sum / static_cast<double>(times_ms.size());
    double mn = *std::min_element(times_ms.begin(), times_ms.end());
    double mx = *std::max_element(times_ms.begin(), times_ms.end());
    double p50 = Percentile(times_ms, 50);
    double p90 = Percentile(times_ms, 90);
    double p99 = Percentile(times_ms, 99);
    double qps = (avg > 0.0) ? (1000.0 / avg) : 0.0;

    std::cout << "\n  ---- 端到端推理性能 ----" << std::endl;
    std::cout << "  warmup 迭代 : " << warmup << std::endl;
    std::cout << "  计时迭代    : " << times_ms.size() << std::endl;
    std::cout << std::fixed << std::setprecision(3);
    std::cout << "  平均延迟    : " << avg << " ms" << std::endl;
    std::cout << "  最小延迟    : " << mn << " ms" << std::endl;
    std::cout << "  最大延迟    : " << mx << " ms" << std::endl;
    std::cout << "  P50         : " << p50 << " ms" << std::endl;
    std::cout << "  P90         : " << p90 << " ms" << std::endl;
    std::cout << "  P99         : " << p99 << " ms" << std::endl;
    std::cout << "  吞吐        : " << qps << " iters/s" << std::endl;
    std::cout.unsetf(std::ios::fixed);
}

} // namespace

// ---- 环境变量设置 (均须在 GEInitializeV2 之前) ----

void SetupProfilingEnv(const Args& args)
{
    if (!args.profiling)
        return;
    setenv("PROFILING_MODE", "true", 1);
    std::string profiling_options = "{\"output\":\"" + args.profiling_output +
                                    "\", \"training_trace\":\"on\", \"task_trace\":\"on\", \"aicpu\":\"on\", "
                                    "\"fp_point\":\"\", \"bp_point\":\"\", \"aic_metrics\":\"PipeUtilization\", "
                                    "\"runtime_api\": \"on\", \"ge_api\":\"l1\"}";
    setenv("PROFILING_OPTIONS", profiling_options.c_str(), 1);
    std::error_code ec;
    std::filesystem::create_directories(args.profiling_output, ec);
    std::cout << "[Profiling] 已开启" << std::endl;
    std::cout << "[Profiling]   PROFILING_MODE=true" << std::endl;
    std::cout << "[Profiling]   PROFILING_OPTIONS=" << profiling_options << std::endl;
    std::cout << "[Profiling]   输出目录: " << args.profiling_output << std::endl;
}

void SetupDumpGraphEnv(const Args& args)
{
    if (!args.dump_graph)
        return;
    // 实测: 当前 GE 版本不读取 DUMP_GRAPH_PATH, 导出文件固定落进程工作目录
    // (run.sh 启动时会 cd 到 --dump_graph 指定目录, 使落盘位置可控)
    setenv("DUMP_GRAPH_PATH", args.dump_graph_dir.c_str(), 1);
    setenv("PRINT_MODEL", "1", 1);
    setenv("DUMP_GE_GRAPH", "2", 1);
    setenv("DUMP_GRAPH_LEVEL", "2", 1);
    std::error_code ec;
    std::filesystem::create_directories(args.dump_graph_dir, ec);
    std::cout << "[DumpGraph] 已开启" << std::endl;
    std::cout << "[DumpGraph]   DUMP_GRAPH_PATH=" << args.dump_graph_dir
              << " PRINT_MODEL=1 DUMP_GE_GRAPH=2 DUMP_GRAPH_LEVEL=2" << std::endl;
    std::cout << "[DumpGraph]   注意: 文件可能落在进程工作目录而非 DUMP_GRAPH_PATH" << std::endl;
}

void SetupAutofuseEnv(const Args& args)
{
    if (!args.autofuse && !args.jit2)
        return;
    // 注意: 自动融合实测会改变数值输出(非逐位等价), 上线前需用真实数据验证精度
    std::string flags;
    if (args.autofuse) {
        flags += "--enable_autofuse=true;--autofuse_enable_pass=" + args.autofuse_passes;
    }
    if (args.jit2) {
        if (!flags.empty())
            flags += ";";
        flags += "--experimental_enable_jit_executor_v2=true";
    }
    setenv("AUTOFUSE_FLAGS", flags.c_str(), 1);
    std::cout << "[AutoFuse] AUTOFUSE_FLAGS=" << flags << std::endl;
    if (args.autofuse) {
        std::cout << "[AutoFuse]   警告: 自动融合会改变数值输出, 需验证精度可接受性" << std::endl;
    }
}

// ---- 预热 + 计时推理; 失败时打印原因并返回 false ----

bool RunInference(const td::EpairModelLoader& loader, const Args& args, const std::vector<gert::Tensor>& inputs,
                  std::vector<double>& times_ms, std::vector<gert::Tensor>& outputs)
{
    for (int i = 0; i < args.warmup; ++i) {
        outputs.clear();
        auto status = loader.RunModelWithStreamAsync(nullptr, inputs, outputs);
        if (status != td::SUCCESS) {
            std::cerr << "[FAIL] warmup RunModelWithStreamAsync, status=" << status << std::endl;
            return false;
        }
        aclrtSynchronizeDevice();
    }
    if (args.warmup > 0) {
        std::cout << "  [OK] 预热完成 (" << args.warmup << " iters)" << std::endl;
    }

    times_ms.reserve(args.iters);
    for (int i = 0; i < args.iters; ++i) {
        outputs.clear();
        auto t0 = std::chrono::steady_clock::now();
        auto status = loader.RunModelWithStreamAsync(nullptr, inputs, outputs);
        auto sync_ret = aclrtSynchronizeDevice();
        auto t1 = std::chrono::steady_clock::now();
        if (status != td::SUCCESS) {
            std::cerr << "[FAIL] RunModelWithStreamAsync iter " << i << ", status=" << status << std::endl;
            return false;
        }
        if (sync_ret != ACL_SUCCESS) {
            std::cerr << "  [WARN] aclrtSynchronizeDevice failed at iter " << i << std::endl;
        }
        times_ms.push_back(std::chrono::duration<double, std::milli>(t1 - t0).count());
    }
    std::cout << "  [OK] 推理完成, 输出数=" << outputs.size() << std::endl;
    return true;
}

void FreeDevicePtrs(const std::vector<void*>& device_ptrs)
{
    for (void* p : device_ptrs)
        aclrtFree(p);
}

int FailCleanup(const std::vector<void*>& device_ptrs)
{
    FreeDevicePtrs(device_ptrs);
    ge::GEFinalizeV2();
    return -1;
}

bool InitGE(const Args& args, std::map<ge::AscendString, ge::AscendString>& ge_opts)
{
    ge_opts = {
        {ge::AscendString("ge.exec.deviceId"), ge::AscendString(args.device.c_str())},
        {ge::AscendString("ge.exec.op_precision_mode"),
         ge::AscendString(std::getenv("IMPLMODE_INI") != nullptr ? std::getenv("IMPLMODE_INI") : "implmode.ini")}};
    if (ge::GEInitializeV2(ge_opts) != ge::SUCCESS) {
        std::cerr << "[FAIL] GEInitializeV2: " << ge::GEGetErrorMsgV3().GetString() << std::endl;
        return false;
    }
    std::cout << "  [OK] GE 初始化完成 (deviceId=" << args.device << ")" << std::endl;
    return true;
}

void FinalizeRun(const Args& args, std::vector<void*>& device_ptrs, std::vector<gert::Tensor>& outputs)
{
    PrintStage(5, kTotalStages, "清理");
    // 输出内存由 GE 分配, 必须在 loader 析构前释放, 否则悬垂指针
    outputs.clear();
    FreeDevicePtrs(device_ptrs);
    std::cout << "  [OK] 输入 device 内存已释放" << std::endl;

    ge::GEFinalizeV2();
    std::cout << "  [OK] GE 已释放" << std::endl;

    if (args.profiling) {
        std::cout << "  [Profiling] 数据已写入: " << args.profiling_output << std::endl;
        std::cout << "  [Profiling] 解析命令: msprof --export=on --output=" << args.profiling_output << std::endl;
    }
    std::cout << "\n" << kSep << "\n 全部完成\n" << kSep << std::endl;
}

int main(int argc, char* argv[])
{
    Args args;
    if (!ParseArgs(argc, argv, args)) {
        PrintUsage(argv[0]);
        return -1;
    }

    SetupProfilingEnv(args);
    SetupDumpGraphEnv(args);
    SetupAutofuseEnv(args);

    // =========================================================
    PrintStage(1, kTotalStages, "GE 初始化");
    std::map<ge::AscendString, ge::AscendString> ge_opts;
    if (!InitGE(args, ge_opts))
        return -1;

    // =========================================================
    PrintStage(2, kTotalStages, "EpairModelLoader 构造 (解析 epair + 构建 GE Graph)");
    std::cout << "  epair: " << args.epair_path << std::endl;
    td::EpairModelLoader loader(args.epair_path.c_str());
    std::cout << "  [OK] 归档加载完成, GE Graph 已构建, 权重已烘焙" << std::endl;

    // =========================================================
    PrintStage(3, kTotalStages, "生成输入 (Device 侧)");
    std::vector<void*> device_ptrs;
    std::vector<gert::Tensor> inputs = BuildRandomInputs(args.input_dir, device_ptrs);
    if (inputs.size() != sizeof(kInputSpecs) / sizeof(kInputSpecs[0])) {
        std::cerr << "[FAIL] 构建输入失败" << std::endl;
        return FailCleanup(device_ptrs);
    }
    std::cout << "  [OK] 共 " << inputs.size() << " 个输入" << std::endl;

    // =========================================================
    PrintStage(4, kTotalStages, "CompileAndLoad + RunModelWithStreamAsync");
    std::map<ge::AscendString, ge::AscendString> compile_opts = ge_opts;
    compile_opts[ge::AscendString("ge.topoSortingMode")] = ge::AscendString("2"); // RDFS
    auto status = loader.CompileAndLoad(compile_opts, nullptr);
    if (status != td::SUCCESS) {
        std::cerr << "[FAIL] CompileAndLoad, status=" << status << std::endl;
        return FailCleanup(device_ptrs);
    }
    std::cout << "  [OK] 编译加载完成" << std::endl;

    std::vector<double> times_ms;
    std::vector<gert::Tensor> outputs;
    if (!RunInference(loader, args, inputs, times_ms, outputs))
        return FailCleanup(device_ptrs);

    PrintPerfSummary(times_ms, args.warmup);
    for (size_t i = 0; i < outputs.size(); ++i)
        PrintOutput(outputs[i], i);

    FinalizeRun(args, device_ptrs, outputs);
    return 0;
}
