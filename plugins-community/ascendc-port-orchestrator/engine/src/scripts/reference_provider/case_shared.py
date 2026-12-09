# ----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software; you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------------------------------------

"""Load the standalone provider's shared logic and stage the engine runtime."""

import argparse
from functools import lru_cache
import importlib.util
from pathlib import Path
import shutil
import sys


def _shared_source():
    directory = Path(__file__).resolve().parent
    staged = directory / "case_gen_shared.py"
    if staged.is_file():
        return staged
    plugin = directory.parents[3]
    return plugin / "scripts" / "reference_provider" / "case_gen.py"


@lru_cache(maxsize=1)
def load_shared_cases():
    source = _shared_source()
    spec = importlib.util.spec_from_file_location("_cannbot_shared_case_gen", source)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def stage_case_generator(destination):
    """Copy all case-generation dependencies into a standalone workspace."""
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).resolve().parent
    for name in ("case_gen.py", "case_schema.py", "case_synth.py", "case_shared.py"):
        shutil.copy2(source / name, destination / name)
    shutil.copy2(_shared_source(), destination / "case_gen_shared.py")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Stage the reference case generator")
    parser.add_argument("destination", type=Path)
    stage_case_generator(parser.parse_args().destination)
