// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// Licensed under the CANN Open Software License Agreement Version 2.0.
import { execFileSync, spawnSync } from "node:child_process";
import { join } from "node:path";
import { linkDshKnowledgeSkills } from "./link-dsh-knowledge-skills.mjs";

export async function initialize({ options, pluginDir, install }) {
  const standalone = options.registerNative !== false;
  const { tool, target } = options;
  const knowledgeConsumer = {
    client: ["dsh", "pi", "hermes"].includes(tool) ? "codex" : tool,
    // The knowledge installer requires the pinned checkout path of a shared dependency.
    useResolvedRoot: true,
    linkSkills: tool === "dsh" ? (root) => linkDshKnowledgeSkills(target, root) : undefined,
  };
  const record = await install(standalone ? { ...options, knowledgeConsumer } : options);
  if (options.tool === "codex") {
    execFileSync(process.env.CANNBOT_PYTHON || "python3", [
      join(pluginDir, "installer", "enable_codex_form.py"),
      join(options.target, ".codex", "config.toml"),
    ], { stdio: "inherit" });
  }
  // Embedded callers manage their own optional runtime.
  if (standalone && process.env.CANNBOT_SKIP_OPMODEL_INSTALL !== "1") {
    const result = spawnSync("bash", [
      join(pluginDir, "installer", "install-opmodel.sh"),
      options.tool,
      options.target,
    ], { stdio: "inherit" });
    if (result.status !== 0) {
      if (process.env.CANNBOT_OPMODEL_STRICT === "1") {
        throw new Error("OpModel setup failed in strict mode", { cause: result.error });
      }
      console.warn("cannbot: OpModel setup unavailable; plugin installation will continue");
    }
  }
  if (standalone && tool === "hermes") {
    console.log("Run hermes skills trust from the target Git project's root to enable project Skills.");
  }
  return record;
}
