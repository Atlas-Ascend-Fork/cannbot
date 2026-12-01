# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Use the task SDK's product identities for platform comparisons."""

import configparser
import json
import os
import platform
from pathlib import Path


def runtime_family(short):
    # PlatformAscendC::SocVersionMap exposes A3 through the A2 runtime enum.
    return "ascend910b" if short == "ascend910_93" else short


def _version_rows(cann_home):
    if not cann_home:
        return
    directory = Path(cann_home) / f"{platform.machine()}-linux/data/platform_config"
    for ini in directory.glob("*.ini"):
        config = configparser.ConfigParser(interpolation=None, strict=False)
        config.read(ini, encoding="utf-8")
        version = config["version"] if "version" in config else {}
        full = version.get("SoC_version", "")
        arch = version.get("NpuArch", "")
        if full and arch.isdecimal():
            short = version.get("Short_SoC_version", "").casefold()
            yield full.casefold(), short, arch


def sdk_product_names(preflight):
    sdk_versions = {}
    families = {}
    cann_home = os.environ.get("ASCEND_HOME_PATH") or os.environ.get(
        "ASCEND_TOOLKIT_HOME"
    )
    if preflight and preflight.is_file():
        for check in json.loads(preflight.read_text(encoding="utf-8")).get(
            "checks", []
        ):
            if check.get("name") == "cann-env" and check.get("status") == "ok":
                cann_home = check["detail"]
                break
    for full, short, arch in _version_rows(cann_home):
        sdk_versions[full] = (arch, short)
        if short:
            families.setdefault(short, set()).add(arch)

    # Keep both meanings when a full SKU is also a different family's short name.
    family_arches = {}
    for short, arches in families.items():
        family_arches.setdefault(f"socversion::{runtime_family(short)}", set()).update(
            arches
        )
    for sku, (arch, _) in sdk_versions.items():
        families.setdefault(sku, set()).add(arch)
    return sdk_versions, families | family_arches


def frozen_short_names(targets, preflight):
    """Retain measured SKU names for offline Query consumers of new manifests."""
    products, _ = sdk_product_names(preflight)
    names = {
        soc: products[soc.casefold()][1]
        for soc in targets
        if soc.casefold() in products
    }
    return {"target_short_socs": names} if names else {}
