// Copyright (c) 2026 CANNBot contributors
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { spawnSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";

// Older development builds own the same roles and project instructions.
function checkPreviousInstall(target, configDir) {
  const registry = join(configDir, "cannbot-plugin.json");
  const instructions = join(target, "AGENTS.md");
  const plugins = existsSync(registry) ? JSON.parse(readFileSync(registry, "utf8")).plugins : [];
  const rules = existsSync(instructions) ? readFileSync(instructions, "utf8") : "";
  for (const previous of ["ascend-mega-kernel-harness", "ascend-mega-kernel-generator"]) {
    if (plugins?.some((entry) => entry?.plugin === previous) || rules.includes(`<!-- cannbot:${previous}:start -->`)) {
      throw new Error(`Found ${previous}. Back up this project and follow the README upgrade steps, or install in a new project.`);
    }
  }
}

const capabilities = ["vector", "physical", "vf_stream"];

function allowPreparation() {
  const env = process.env;
  return env.CANNBOT_MEGA_KERNEL_PREPARE === "1" &&
    ![env.CANNBOT_SKIP_DEPENDENCY_REPOS, env.CANNBOT_OFFLINE, env.PIP_NO_INDEX,
      env.UV_OFFLINE, env.npm_config_offline, env.NPM_CONFIG_OFFLINE]
      .some((value) => /^(1|true|yes|on)$/i.test(value?.trim()));
}

// The installed design skill owns discovery, version checks and isolated caches.
// Only an offline check confirms what the current Python and HOME can reuse.
function checkDesignTools(options, skillsDir) {
  const script = join(skillsDir, "ascend-mega-kernel-design", "scripts", "estimate.py");
  const doctor = (prepare) => {
    const args = prepare ? ["doctor", ...prepare] : ["--offline", "doctor"];
    const run = spawnSync(process.env.CANNBOT_PYTHON || "python3", ["-B", script, ...args], {
      cwd: options.target, encoding: "utf8", timeout: prepare ? 360000 : 75000,
    });
    if (run.error || run.status !== 0) throw new Error(run.error?.code || `exit ${run.status}`);
    const report = JSON.parse(run.stdout);
    if (!report?.capabilities || !capabilities.some((name) => Object.hasOwn(report.capabilities, name))) {
      throw new Error("unsupported doctor format");
    }
    return report;
  };

  try {
    if (!existsSync(script)) throw new Error("installed skill has no estimate.py");
    let report = doctor();
    const missing = capabilities.filter((name) => !report.capabilities[name] &&
      report.diagnostics?.[name]?.code !== "unsupported_platform");
    let prepared;
    if (missing.length && allowPreparation()) {
      console.log(`  Preparing design tools in the user cache: ${missing.join(", ")}`);
      prepared = doctor(missing);
      report = doctor();
    }
    const status = capabilities.map((name) => {
      if (report.capabilities[name]) return `${name}=ready`;
      const attempted = prepared?.diagnostics?.[name];
      const reason = (attempted?.code !== "ready" && attempted?.reason) || report.diagnostics?.[name]?.reason;
      return `${name}=unavailable${reason ? " (" + reason + ")" : ""}`;
    }).join(", ");
    const scope = "Recheck estimate.py --offline doctor if Python or HOME changes.";
    if (capabilities.some((name) => !report.capabilities[name])) {
      console.warn(`  Design tools degraded: ${status}. ${scope}`);
      if (missing.length && !prepared) {
        console.warn("  No downloads. To allow preparation, reinstall with CANNBOT_MEGA_KERNEL_PREPARE=1 in an online environment.");
      }
    } else if (options.summary !== false) {
      console.log(`  Design tools: ${status}. ${scope}`);
    }
  } catch (error) {
    const reason = error instanceof SyntaxError ? "invalid doctor JSON" : error.message;
    console.warn(`  Design tools unverified (${reason}). Check the installed skill with estimate.py --offline doctor.`);
  }
}

export async function initialize({ options, install, pathsFor }) {
  if (options.dryRun) return install(options);
  const { configDir, skillsDir } = pathsFor(options.target, options.tool);
  if (options.tool === "opencode") checkPreviousInstall(options.target, configDir);
  const result = await install(options);
  checkDesignTools(options, skillsDir);
  if (options.tool !== "opencode") return result;

  // The project listener stays idle until /audit. Reuse the managed-file
  // checks in the CLI and keep ordinary generation available on failure.
  if (process.platform !== "linux") {
    console.warn("  /audit skipped: the OpenCode listener requires Linux or WSL.");
    return result;
  }
  const script = join(".cannbot", "plugins", options.pluginId, "scripts", "audit.py");
  const setup = spawnSync("python3", ["-EsB", script, "enable"], {
    cwd: options.target, encoding: "utf8", timeout: 15000,
  });
  if (setup.error || setup.status !== 0) {
    const detail = setup.error?.message || setup.stderr.trim() || `exit ${setup.status}`;
    console.warn(`  /audit setup failed: ${detail}`);
  } else if (options.summary !== false) {
    console.log("  Optional: start a Mega Kernel request with /audit to record this task locally.");
  }
  return result;
}
