// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// Licensed under the CANN Open Software License Agreement Version 2.0.
import { execFileSync } from "node:child_process";
import { join } from "node:path";

export async function initialize({ options, pluginDir, install }) {
  const record = await install(options);
  if (options.tool === "codex") {
    execFileSync(process.env.CANNBOT_PYTHON || "python3", [
      join(pluginDir, "installer", "enable_codex_form.py"),
      join(options.target, ".codex", "config.toml"),
    ], { stdio: "inherit" });
  }
  return record;
}
