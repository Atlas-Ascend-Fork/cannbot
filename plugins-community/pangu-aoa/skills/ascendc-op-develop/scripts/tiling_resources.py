# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Read the logical device's core counts and matching CANN profile's UB capacity."""

import argparse
import json
import logging
import sys

import torch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--device", type=int, help="Logical device, default: current device"
    )
    args = parser.parse_args()
    device = torch.npu.current_device() if args.device is None else args.device
    props = torch.npu.get_device_properties(device)
    result = {
        "logical_device": device,
        "soc": props.name,
        "vector_cores": getattr(props, "vector_core_num", None),
        "cube_cores": getattr(props, "cube_core_num", None),
        "ub_bytes": None,
    }
    try:
        from tbe.common import platform

        platform.set_current_compile_soc_info(props.name)
        profile = platform.get_soc_spec("FULL_SOC_VERSION")
        if profile == props.name:
            result["ub_bytes"] = int(platform.get_soc_spec("UB_SIZE"))
        else:
            result["profile_note"] = (
                f"Device {props.name} resolved to profile {profile}"
            )
    except (ImportError, AttributeError, RuntimeError, ValueError, TypeError) as exc:
        result["profile_note"] = str(exc)
    logging.info("%s", json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
    main()
