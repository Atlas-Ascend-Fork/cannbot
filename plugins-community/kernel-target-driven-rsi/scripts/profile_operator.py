#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Profile each pinned CANN Bench operator case using its built cann_bench runtime."""

import argparse
from functools import partial
from hashlib import sha256
import importlib.util
from inspect import Parameter, signature
from pathlib import Path
import sys

from operator_plan import MARKER, MARKER_CAST, write_json

from campaign_foundation.config import CampaignConfig
from campaign_foundation.operator_identity import (
    pinned_operator_symbol,
    registered_callable,
)
from campaign_foundation.realization import source_hashes
from campaign_foundation.state import _digest
from cost_model.cli_output import console_logger
from cost_model.contracts import read_campaign
from cost_model.profile import file_digest


def load_adapter(path):
    spec = importlib.util.spec_from_file_location(
        "crc_profile_adapter", path.resolve(strict=True)
    )
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    return adapter


def to_device(value, torch, device):
    if isinstance(value, torch.Tensor):
        return value.to(device)
    if isinstance(value, list):
        return [to_device(item, torch, device) for item in value]
    if isinstance(value, tuple):
        return tuple(to_device(item, torch, device) for item in value)
    return value


def prepare_params(case, generator, param_builder, golden, input_hook, proto_inputs):
    seed = int.from_bytes(sha256(case.case_id.encode()).digest()[:8], "big") % (2**31)
    inputs = generator.generate_input_tensors_from_case(
        case.input_shapes, case.dtypes, case.value_ranges, seed=seed
    )
    if input_hook is None:
        return param_builder.build_call_params(golden, case, inputs)
    # Match CannEvaluator's get_input convention, including optional tensors
    # and hooks that return tensors in the order of the callable signature.
    hook_params = dict(case.attrs)
    hook_params.update(
        {
            spec.name: inputs[i] if i < len(inputs) else None
            for i, spec in enumerate(proto_inputs)
        }
    )
    hook_params.setdefault("skip2_exist", True)
    tensors = iter(input_hook(**hook_params))
    params = {}
    for name, param in signature(golden).parameters.items():
        if "Tensor" in str(param.annotation):
            params[name] = next(tensors, None)
        elif name in case.attrs:
            params[name] = case.attrs[name]
        elif param.default is not Parameter.empty:
            params[name] = param.default
    return params


def default_preparer(config, symbol, torch):
    from kernel_eval.benches.cann_loader import CannTaskLoader, GoldenLoader
    from kernel_eval.data.data_generator import DataGenerator
    from kernel_eval.utils.param_builder import ParamBuilder

    tasks = str(Path(config.bench_checkout).resolve() / "tasks")
    loader = GoldenLoader(bench_root=tasks)
    golden = loader.get_golden_function(config.rel_path)
    if golden.__name__ != symbol:
        raise ValueError("CANN Bench golden and pinned callable disagree")
    input_hook = loader.get_input_function(config.rel_path)
    proto = CannTaskLoader(bench_root=tasks).get_operator(config.rel_path)
    generator, builder = DataGenerator(), ParamBuilder()

    def prepare(case, operation, device):
        params = prepare_params(
            case, generator, builder, golden, input_hook, proto.inputs
        )
        return partial(
            operation,
            **{name: to_device(value, torch, device) for name, value in params.items()},
        )

    return prepare


def default_marker(torch, device):
    data = torch.rand((128, 1024, 1024), device=device, dtype=torch.float16)
    return MARKER, [MARKER_CAST], partial(torch.argmax, data)


def runtime_extension(package, runtime):
    from importlib import import_module

    extension = Path(import_module(f"{package.__name__}._C").__file__).resolve()
    if (
        Path(package.__file__).resolve().parent != runtime / "cann_bench"
        or extension.parent != runtime / "cann_bench"
    ):
        raise ValueError(
            "the runtime did not provide the loaded cann_bench package and extension"
        )
    return extension


def _profile_inputs_changed(args, source_pin, extension, extension_pin, adapter_pin):
    if _digest(args.source) != source_pin:
        return True
    return bool(
        file_digest(extension) != extension_pin
        or (args.adapter and file_digest(args.adapter) != adapter_pin)
    )


def _capture_arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("campaign", "source", "runtime", "output"):
        parser.add_argument(f"--{flag}", required=True, type=Path)
    parser.add_argument(
        "--adapter",
        type=Path,
        help="Python module with prepare and/or prepare_marker hooks",
    )
    parser.add_argument("--samples", type=int, default=10)
    parser.add_argument("--warmup", type=int, default=10)
    parser.add_argument(
        "--fresh-inputs",
        action="store_true",
        help="prepare a fresh invocation outside the markers for each call",
    )
    args = parser.parse_args()
    if args.samples < 2 or args.warmup < 0:
        parser.error("take at least two samples and zero or more warmup calls")
    return args


def _profile_repetitions(args, prepare_case, torch, mark):
    call = None if args.fresh_inputs else prepare_case()
    for _ in range(args.warmup):
        (prepare_case() if call is None else call)()
    torch.npu.synchronize()
    for _ in range(args.samples):
        invoke = prepare_case() if call is None else call
        mark()
        torch.npu.synchronize()
        invoke()
        torch.npu.synchronize()
        mark()
        torch.npu.synchronize()
        del invoke
    del call


def _case_loader(loader_type, config, campaign):
    loader = loader_type(
        bench_root=str(Path(config.bench_checkout).resolve() / "tasks")
    )
    cases = {case.case_id: case for case in loader.scan_by_rel_path(config.rel_path)}
    if set(cases) != set(campaign.case_ids):
        raise ValueError("CANN Bench case loader disagrees with the campaign")
    return cases


def _capture_source_identity(args, config):
    runtime = args.runtime.resolve(strict=True)
    pins = source_hashes(args.source, config.operator)
    if source_hashes(runtime, config.operator) != pins:
        raise ValueError("runtime and source contain different operator code")
    source_pin = _digest(args.source)
    return runtime, pins, source_pin


def _open_capture_runtime(runtime, config, campaign, torch, symbol):
    sys.path[:0] = [str(runtime), str(Path(config.bench_checkout).resolve() / "src")]
    import cann_bench
    from kernel_eval.benches.cann_loader import CannCaseLoader

    extension = runtime_extension(cann_bench, runtime)
    extension_pin = file_digest(extension)
    cases = _case_loader(CannCaseLoader, config, campaign)
    operation = registered_callable(cann_bench, torch, symbol)
    return extension, extension_pin, cases, operation


def _profile_adapter(args, config, symbol, torch, device):
    adapter_pin = file_digest(args.adapter) if args.adapter else None
    adapter = load_adapter(args.adapter) if args.adapter else None
    prepare = getattr(adapter, "prepare", None) or default_preparer(
        config, symbol, torch
    )
    marker, auxiliary, mark = getattr(adapter, "prepare_marker", default_marker)(
        torch, device
    )
    return adapter_pin, prepare, marker, auxiliary, mark


def main():
    progress = console_logger(__name__, sys.stdout)
    args = _capture_arguments()
    config = CampaignConfig.load(args.campaign)
    config.verify_sources()
    campaign = read_campaign(args.campaign)
    symbol = pinned_operator_symbol(config)
    runtime, pins, source_pin = _capture_source_identity(args, config)

    import torch
    import torch_npu  # noqa: F401 - registers the NPU backend

    extension, extension_pin, cases, operation = _open_capture_runtime(
        runtime, config, campaign, torch, symbol
    )
    device_id = int(config.device)
    device = f"npu:{device_id}"
    torch.npu.set_device(device_id)
    adapter_pin, prepare, marker, auxiliary, mark = _profile_adapter(
        args, config, symbol, torch, device
    )
    with torch.inference_mode():
        for case_id in campaign.case_ids:
            prepare_case = partial(prepare, cases[case_id], operation, device)
            _profile_repetitions(args, prepare_case, torch, mark)
            progress.info(f"captured case {case_id}")
    if _profile_inputs_changed(args, source_pin, extension, extension_pin, adapter_pin):
        raise ValueError(
            "source, extension or capture adapter changed during profiling"
        )
    write_json(
        args.output,
        {
            "identity": campaign.identity,
            "task_hashes": campaign.task_hashes,
            "case_ids": campaign.case_ids,
            "source_hashes": pins,
            "source_sha256": source_pin,
            "samples": args.samples,
            "runtime": str(runtime),
            "extension": str(extension),
            "extension_sha256": extension_pin,
            "device": torch.npu.get_device_name(device_id),
            "marker": marker,
            "marker_auxiliary": auxiliary,
            "marker_mode": "paired",
            "adapter_sha256": adapter_pin,
        },
    )


if __name__ == "__main__":
    main()
