// SPDX-License-Identifier: MIT

import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import test from "node:test";

const installer = resolve(import.meta.dirname, "..", "bin", "cannbot.js");
const repository = resolve(import.meta.dirname, "../..");
const plugin = "kernel-target-driven-rsi";
const sourceRoot = join(repository, "plugins-community", plugin);
const readJson = (path) => JSON.parse(readFileSync(path, "utf8"));

const installations = ["repository", "package"].flatMap((source) =>
  ["codex", "claude", "opencode", "dsh"].map((tool) => ({ source, tool })));

for (const { source, tool } of installations) {
  test(`CRC ${source} installation for ${tool} exposes one complete workflow`, (t) => {
    const target = mkdtempSync(join(tmpdir(), "cannbot-crc-"));
    t.after(() => rmSync(target, { recursive: true, force: true }));
    const args = [installer, "install", plugin, "--tool", tool, "--target", target];
    if (source === "repository") args.push("--source", repository);
    const install = spawnSync(process.execPath, args, {
      cwd: target, encoding: "utf8", timeout: 30000,
      env: { ...process.env, HOME: join(target, "home"), CANNBOT_SKIP_CODEX_PLUGIN_ADD: "1",
        CANNBOT_SKIP_OPENCODE_PLUGIN_ADD: "1" },
    });
    assert.equal(install.status, 0, install.stderr || install.error?.message);

    const registry = readJson(join(target, `.${tool}`, "cannbot-plugin.json"));
    const record = registry.plugins.find((entry) => entry.plugin === plugin);
    const assets = join(target, record.assets);
    for (const path of [
      "scripts/run_optimization.py", "scripts/run_workflow.py", "cost_model/contracts.py", "quickstart.md",
      "scripts/standalone_baseline.py", "examples/README.md",
      "config/campaign.standalone.example.json", "config/standalone.agent_settings.json",
      "examples/evaluate_add.py", "docs/standalone.md", "cost_model/standalone.py", "evo_optimization/src/campaign_foundation/standalone_steps.py",
      "cost_model/initialize.py", "tests/cost_model/test_initialization_recovery.py",
      "evo_optimization/src/campaign_foundation/staged_plans.py",
      "evo_optimization/src/campaign_foundation/codex_runner.py", "config/agent_settings.json",
      "evo_optimization/src/campaign_foundation/agent_runner.py",
      "cost_model/scoring.py", "evo_optimization/src/campaign_foundation/realization.py",
      "cost_model/resources.py", "cost_model/selection.py", "tests/cost_model/test_resource_model.py",
      "cost_model/residual.py", "cost_model/feedback.py", "tests/cost_model/test_feedback.py",
      "cost_model/pointwise.py", "cost_model/calibrations/pointwise-910b4.json",
      "cost_model/matmul.py", "cost_model/calibrations/dense-matmul-910b4.json",
      "tests/cost_model/test_dense_matmul.py",
      "cost_model/trace_audit.py", "cost_model/transfer.py", "tests/cost_model/test_remaining.py",
      "tests/evo_optimization/test_realization.py",
      "evo_optimization/src/campaign_foundation/staged.py", "config/optimization.json",
      "evo_optimization/src/campaign_foundation/state.py",
      "evo_optimization/src/campaign_foundation/build_cache.py",
      "ideas/README.md", "tests/evo_optimization/test_staged.py",
      "scripts/prepare_exp_smoke.py", "examples/exp_smoke_kernel.h",
      "workflows/exp-smoke.yaml",
    ]) {
      assert.ok(existsSync(join(assets, path)), `missing installed asset ${path}`);
      assert.equal(readFileSync(join(assets, path), "utf8"), readFileSync(join(sourceRoot, path), "utf8"),
        `installed asset differs from source: ${path}`);
    }
    assert.deepEqual(readJson(join(assets, "config", "optimization.json")),
      readJson(join(sourceRoot, "config", "optimization.json")));
    assert.equal(record.skills.length, 1);
    const skillDir = ["opencode", "codex"].includes(tool) ? ".agents" : `.${tool}`;
    assert.equal(record.skills[0], join(skillDir, "skills", plugin));
    assert.ok(existsSync(join(target, record.skills[0], "SKILL.md")));
    assert.equal(record.agents.length, 2);

    const workflow = readFileSync(join(assets, "workflows", `${plugin}.yaml`), "utf8");
    assert.equal(workflow, readFileSync(join(sourceRoot, "workflows", `${plugin}.yaml`), "utf8"));
    assert.deepEqual([...workflow.matchAll(/^  - id: (.+)$/gm)].map((match) => match[1]), [plugin]);
    for (const phase of ["executor", "verifier"]) {
      const role = workflow.match(new RegExp(`^    ${phase}: (.+)$`, "m"))[1];
      const ext = tool === "codex" ? "toml" : "md";
      assert.ok(existsSync(join(target, `.${tool}`, "agents", `${role}.${ext}`)));
    }
  });
}
