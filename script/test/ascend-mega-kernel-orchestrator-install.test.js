// Copyright (c) 2026 CANNBot contributors
// SPDX-License-Identifier: MIT

import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { cpSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, renameSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import test from "node:test";
import { assemblePlugins } from "../lib/plugin-bundle.js";

const repository = resolve(import.meta.dirname, "../..");
const plugin = "ascend-mega-kernel-orchestrator";
const vendor = resolve(process.env.CANNBOT_SKILLS_PATH || join(repository, "vendor", "cannbot-skills"));
const roles = ["specifier", "designer", "developer", "validator"];
const bundled = join(repository, "plugins-community", plugin, "skills");
const shared = join(vendor, "ops");
const skills = [
  [bundled, "ascend-mega-kernel-design", "designer"],
  [bundled, "kernel-swimlane", "designer"],
  [shared, "cannbot-dsl-env-check", "language"],
  [shared, "cannbot-dsl-best-practice", "language"],
  [shared, "ops-profiling", "developer", "validator"],
];
const read = (path) => readFileSync(path, "utf8");

test("Mega Kernel only prepares missing design tools with explicit network permission", (t) => {
  const root = mkdtempSync(join(tmpdir(), "cannbot-mega-design-"));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const scripts = join(root, "skill path", "ascend-mega-kernel-design", "scripts");
  mkdirSync(scripts, { recursive: true });
  // Simulate an installed skill, including an offline recheck in a fresh process.
  // The online branch must never invoke a real dependency manager in a test.
  writeFileSync(join(scripts, "estimate.py"), `
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
with Path("calls").open("a") as out:
    print(" ".join(args), file=out)
scenario = os.environ["SCENARIO"]
if scenario == "error":
    sys.exit(2)
if scenario == "malformed":
    print("{}")
    sys.exit()
result = {"capabilities": {"vector": {"version": "local"}, "physical": None, "vf_stream": None}}
if scenario != "legacy":
    result["diagnostics"] = {
        "physical": {"code": "unsupported_platform", "reason": "unsupported ABI"},
        "vf_stream": {"code": "offline_missing", "reason": "cache miss"},
    }
if args[0] == "doctor":
    if scenario == "failure":
        result["diagnostics"]["vf_stream"] = {"code": "fetch_failed", "reason": "fetch failed"}
    else:
        Path("prepared").touch()
if Path("prepared").exists() or scenario == "ready":
    result["capabilities"]["vf_stream"] = {"version": "cached"}
if scenario == "ready":
    result["capabilities"]["physical"] = {"version": "cached"}
print(json.dumps(result))
`);
  const entry = join(repository, "plugins-community", plugin, "scripts", "install.mjs");
  const code = `
    import { pathToFileURL } from "node:url";
    const { initialize } = await import(pathToFileURL(process.argv[1]));
    await initialize({
      options: { target: process.cwd(), tool: "claude" },
      pathsFor: () => ({ skillsDir: process.argv[2] }),
      install: async () => {},
    });
  `;
  const call = (scenario, overrides = {}) => {
    const env = { ...process.env, SCENARIO: scenario, HOME: root };
    for (const key of ["CANNBOT_MEGA_KERNEL_PREPARE", "CANNBOT_SKIP_DEPENDENCY_REPOS", "CANNBOT_OFFLINE",
      "PIP_NO_INDEX", "UV_OFFLINE", "npm_config_offline", "NPM_CONFIG_OFFLINE"]) delete env[key];
    writeFileSync(join(root, "calls"), "");
    const result = spawnSync(process.execPath, ["--input-type=module", "-e", code, entry, join(root, "skill path")],
      { cwd: root, env: { ...env, ...overrides }, encoding: "utf8", timeout: 10000 });
    assert.ifError(result.error);
    assert.equal(result.status, 0, result.stderr);
    return { ...result, calls: read(join(root, "calls")).trim().split("\n") };
  };
  const optIn = { CANNBOT_MEGA_KERNEL_PREPARE: "1" };
  const offline = "--offline doctor";
  const legacy = call("legacy");
  assert.deepEqual(legacy.calls, [offline]);
  assert.match(legacy.stderr, /vector=ready, physical=unavailable, vf_stream=unavailable/);
  assert.match(legacy.stderr, /CANNBOT_MEGA_KERNEL_PREPARE=1/);
  for (const restriction of ["CANNBOT_SKIP_DEPENDENCY_REPOS", "CANNBOT_OFFLINE", "PIP_NO_INDEX", "UV_OFFLINE", "npm_config_offline"]) {
    assert.deepEqual(call("missing", { ...optIn, [restriction]: "1" }).calls, [offline], restriction);
  }
  assert.match(call("error", optIn).stderr, /Design tools unverified .*exit 2/);
  assert.match(call("malformed", optIn).stderr, /unsupported doctor format/);
  assert.deepEqual(call("ready", optIn).calls, [offline]);
  const failed = call("failure", optIn);
  assert.deepEqual(failed.calls, [offline, "doctor vf_stream", offline]);
  assert.match(failed.stderr, /unsupported ABI.*fetch failed/);
  const prepared = call("missing", optIn);
  assert.deepEqual(prepared.calls, [offline, "doctor vf_stream", offline]);
  assert.match(prepared.stderr, /physical=unavailable.*vf_stream=ready/);
  assert.deepEqual(call("missing", optIn).calls, [offline]);
});

for (const source of ["repository", "package"]) {
  test(`Mega Kernel ${source} installs four OpenCode subagents and rechecks plan evidence`, (t) => {
    const root = mkdtempSync(join(tmpdir(), "cannbot-mega-"));
    t.after(() => rmSync(root, { recursive: true, force: true }));
    const target = join(root, "project");
    mkdirSync(target);
    const cli = source === "repository" ? join(repository, "script") : join(root, "package");
    if (source === "package") {
      // Assemble just this plugin against the same skill checkout as the source test.
      const sourceRoot = join(root, "source");
      const pluginPath = join("plugins-community", plugin);
      cpSync(join(repository, pluginPath), join(sourceRoot, pluginPath), { recursive: true });
      cpSync(join(repository, "plugins-official/LICENSE"), join(sourceRoot, "plugins-official/LICENSE"));
      mkdirSync(join(sourceRoot, "vendor"));
      symlinkSync(vendor, join(sourceRoot, "vendor/cannbot-skills"), "junction");
      assemblePlugins(sourceRoot, join(cli, "dist"), [plugin]);
      for (const entry of ["bin", "lib", "package.json"]) {
        cpSync(join(repository, "script", entry), join(cli, entry), { recursive: true });
      }
    }
    const env = { ...process.env, HOME: join(root, "home"), CANNBOT_SKIP_OPENCODE_PLUGIN_ADD: "1",
      CANNBOT_OFFLINE: "1", GIT_ALLOW_PROTOCOL: "file", PYTHONUTF8: "1" };
    delete env.CANNBOT_SOURCE_ROOT;
    delete env.CANNBOT_SKILLS_PATH;
    function run(command, args, expected = 0) {
      const result = spawnSync(command, args, { cwd: target, env, encoding: "utf8", timeout: 30000 });
      assert.ifError(result.error);
      assert.equal(result.status, expected, result.stderr || result.stdout);
      return result;
    }

    const instructions = join(target, "AGENTS.md");
    const existing = "# Existing project rules\n";
    writeFileSync(instructions, existing);
    const args = [join(cli, "bin/cannbot.js"), "install", plugin, "--tool", "opencode", "--target", target];
    if (source === "repository") args.push("--source", repository, "--skills", vendor);
    const listener = join(target, ".opencode", "plugins", "ascend-mega-kernel-audit.ts");
    const preview = JSON.parse(run(process.execPath, [...args, "--dry-run", "--json"]).stdout);
    assert.equal(preview.initializer.valid, true);
    assert.equal(preview.initializer.executed, false);
    assert.equal(existsSync(join(env.HOME, ".cache", "ascend-mega-kernel-design")), false);
    assert.equal(existsSync(listener), false);
    assert.equal(read(instructions), existing);

    const initial = run(process.execPath, args);
    assert.match(initial.stdout + initial.stderr, /Design tools.*vector=.*physical=.*vf_stream=/);
    assert.doesNotMatch(initial.stdout, /Preparing design tools/);
    if (process.platform === "linux") {
      assert.match(initial.stdout, /\/audit/);
      assert.equal(read(listener), read(join(target, ".cannbot", "plugins", plugin, "hooks/opencode/audit.ts")));
    } else {
      assert.match(initial.stderr, /\/audit skipped/);
      assert.equal(existsSync(listener), false);
    }
    const first = read(instructions);
    assert.ok(first.startsWith(existing));
    // Reinstall into a project with leftover 0.3 resources.
    const scripts = join(target, ".cannbot", "plugins", plugin, "scripts");
    mkdirSync(scripts, { recursive: true });
    for (const old of ["check_delivery.py", "verdict.py"]) writeFileSync(join(scripts, old), "# retired");
    run(process.execPath, args);
    assert.equal(read(instructions), first);

    assert.equal(first.split(`<!-- cannbot:${plugin}:start -->`).length, 2);
    const registry = JSON.parse(read(join(target, ".opencode/cannbot-plugin.json")));
    const entries = registry.plugins.filter((entry) => entry.plugin === plugin);
    assert.equal(entries.length, 1);
    const [record] = entries;
    assert.equal(record.source.kind, source);
    const agent = (role) => join(".opencode", "agents", `mega-kernel-${role}.md`);
    const skill = (name) => join(".agents", "skills", name);
    assert.deepEqual(record.agents.sort(), roles.map(agent).sort());
    assert.deepEqual(record.skills.sort(), skills.map(([, name]) => skill(name)).sort());
    const assets = join(".cannbot", "plugins", plugin);
    assert.equal(record.assets, assets);
    const installed = join(target, assets);
    if (process.platform === "linux") {
      assert.equal(read(listener), read(join(installed, "hooks/opencode/audit.ts")));
      assert.equal(existsSync(join(target, "ops")), false);
      assert.ok(read(listener).includes(`"plugins", "${plugin}", "scripts", "audit.py"`));
      writeFileSync(listener, "// user-owned changes\n");
      const conflict = run(process.execPath, args);
      assert.match(conflict.stderr, /\/audit setup failed: .*unmanaged or edited/);
      assert.doesNotMatch(conflict.stdout, /start a Mega Kernel request with \/audit/);
      assert.equal(read(listener), "// user-owned changes\n");
      assert.equal(read(instructions), first);
    }
    // A legacy installation owns the same roles. Never overwrite local changes
    // while the old registration or the old instruction block is still active.
    const upgrade = join(root, "upgrade");
    const upgradeArgs = args.map((arg) => arg === target ? upgrade : arg);
    const upgradeInstructions = join(upgrade, "AGENTS.md");
    const registryPath = join(upgrade, ".opencode", "cannbot-plugin.json");
    const customRole = join(upgrade, ".opencode", "agents", "mega-kernel-designer.md");
    const otherEntry = { plugin: "other-plugin", tool: "opencode" };
    const archive = join(upgrade, "ops/example/audit/R1/REVIEW.md");
    mkdirSync(dirname(customRole), { recursive: true });
    mkdirSync(dirname(archive), { recursive: true });
    writeFileSync(archive, "historical review");
    writeFileSync(customRole, "local edits");
    for (const previous of ["ascend-mega-kernel-harness", "ascend-mega-kernel-generator"]) {
      const oldBlock = `<!-- cannbot:${previous}:start -->\nold rules\n<!-- cannbot:${previous}:end -->\n`;
      writeFileSync(upgradeInstructions, existing);
      writeFileSync(registryPath, JSON.stringify({ schemaVersion: 2, plugins: [otherEntry, { plugin: previous }] }));
      const blocked = run(process.execPath, upgradeArgs, 1);
      assert.ok(blocked.stderr.includes(previous));
      assert.equal(read(customRole), "local edits");
      writeFileSync(registryPath, JSON.stringify({ schemaVersion: 2, plugins: [otherEntry] }));
      writeFileSync(upgradeInstructions, existing + oldBlock);
      const remaining = run(process.execPath, upgradeArgs, 1);
      assert.ok(remaining.stderr.includes(previous));
      assert.equal(read(upgradeInstructions), existing + oldBlock);
      assert.equal(read(customRole), "local edits");
    }

    // Complete the documented migration, preserving the operator and its history.
    writeFileSync(upgradeInstructions, existing);
    renameSync(customRole, join(root, "saved-designer.md"));
    run(process.execPath, upgradeArgs);
    const upgraded = JSON.parse(read(registryPath));
    assert.deepEqual(upgraded.plugins.map((p) => p.plugin).sort(), [plugin, otherEntry.plugin].sort());
    assert.deepEqual(upgraded.plugins.find((entry) => entry.plugin === otherEntry.plugin), otherEntry);
    assert.equal(read(upgradeInstructions), first);
    assert.equal(read(archive), "historical review");
    assert.equal(read(join(root, "saved-designer.md")), "local edits");

    // A different client must not activate the project's OpenCode listener.
    const other = join(root, "claude project");
    const claude = args.map((arg) => arg === target ? other : arg === "opencode" ? "claude" : arg);
    run(process.execPath, claude);
    assert.equal(existsSync(join(other, ".opencode/plugins/ascend-mega-kernel-audit.ts")), false);
    assert.equal(existsSync(join(other, ".cannbot/mega-kernel-audit")), false);

    for (const role of roles) {
      const body = read(join(target, agent(role)));
      assert.match(body, new RegExp("^name: mega-kernel-" + role + "$", "m"));
      assert.match(body, /^mode: subagent$/m);
      assert.ok(first.includes("mega-kernel-" + role));
      assert.doesNotMatch(body, /SKILL\.md|render_design\.py|tests\/golden\.py|\.cannbot\/plugins\//);
    }

    // Follow the installed links, including links relative to the workflow file.
    function documents(path) {
      const links = [...read(path).matchAll(/\]\(([^)#]+\.md)(?:#[^)]*)?\)/g)];
      return links.filter(([, ref]) => !/^https?:\/\//i.test(ref)).map(([, ref]) => {
        const file = resolve(dirname(path), ref);
        assert.match(read(file), /^# /m, file);
        return file;
      });
    }
    const workflow = join(installed, "workflows/orchestration.md");
    const delivery = join(installed, "workflows/delivery.md");
    const language = join(installed, "workflows/languages/cannbot-dsl.md");
    const entry = documents(instructions);
    assert.ok(entry.includes(workflow));
    for (const role of roles) {
      assert.ok(entry.includes(join(installed, "agents/mega-kernel-" + role + ".md")));
    }
    const links = documents(workflow);
    assert.ok(links.includes(delivery) && links.includes(language));
    const profiling = join(installed, "workflows/profiling.md");
    assert.ok(links.includes(profiling));
    assert.ok(documents(profiling).includes(delivery));
    assert.ok(read(profiling).includes("`ops-profiling`"));
    const languageLinks = documents(language);
    assert.ok(languageLinks.includes(delivery) && languageLinks.includes(profiling));
    const resources = documents(delivery);
    assert.ok(resources.includes(language));
    for (const name of ["SPEC", "DESIGN", "REPORT", "request", "result", "progress", "validation"]) {
      assert.ok(resources.includes(join(installed, "templates", name + ".md")), name);
    }
    for (const name of ["DESIGN", "REPORT"]) {
      assert.match(read(join(installed, "templates", name + ".md")), /\]\(DESIGN\.html\)/);
    }
    for (const [skillRoot, name, ...guides] of skills) {
      const dir = join(target, skill(name));
      assert.match(read(join(dir, "SKILL.md")), new RegExp("^name: " + name + "$", "m"));
      for (const guide of guides) {
        const path = guide === "language" ? language : join(target, agent(guide));
        assert.ok(read(path).includes("`" + name + "`"), `${guide} does not reference ${name}`);
      }
      if (source === "repository") assert.equal(realpathSync(dir), realpathSync(join(skillRoot, name)));
      else assert.ok(lstatSync(dir).isDirectory());
    }
    for (const old of ["check_delivery.py", "verdict.py"]) {
      assert.equal(existsSync(join(installed, "scripts", old)), false);
    }

    // Check the installed collector's targeted modes without replaying a kernel.
    const profiler = join(skill("ops-profiling"), "msopprof-visualization");
    assert.ok(existsSync(join(target, profiler, "SKILL.md")));
    assert.ok(existsSync(join(target, profiler, "scripts/run_pipeline.py")));
    for (const [feature, metric] of [["timeline", "PipeTimeline"], ["instruction-timeline", "InstrTimeline"]]) {
      const output = run("python3", ["-B", join(profiler, "scripts/collect.py"), "--explain", feature]);
      const plan = JSON.parse(output.stdout);
      assert.deepEqual(plan.collector_blocks, [feature.replaceAll("-", "_")]);
      assert.equal(plan.metric_policy[plan.collector_block][0].toLowerCase(), metric.toLowerCase());
    }

    // A plan without a strict contract remains conditional.
    const swimlane = skill("kernel-swimlane");
    const cliPath = join(swimlane, "scripts/swimlane.py");
    const plan = JSON.parse(read(join(target, swimlane, "assets/examples/synchronization.json")));
    delete plan.schedule_contract;
    const input = join(target, "plan.json");
    writeFileSync(input, JSON.stringify(plan));
    run("python3", ["-B", cliPath, "validate", input, "--out", "validation.json"]);
    const feedback = ["-B", join(skill("ascend-mega-kernel-design"), "scripts/estimate.py"),
      "schedule-feedback", input, "validation.json"];
    const result = JSON.parse(run("python3", feedback).stdout);
    assert.equal(result.status, "conditional");
    assert.equal(result.eligible_for_verified_ranking, false);

    // Export and relocate an actual multi-template page without the originating project.
    const docs = join(target, "docs");
    const render = ["-B", cliPath, "render", input, "--out", docs];
    run("python3", render);
    assert.ok(existsSync(join(docs, "DESIGN.html")));
    const second = { ...plan, id: "other", title: "Another schedule" };
    writeFileSync(input, JSON.stringify({ version: 3, title: "Example", templates: [plan, second] }));
    run("python3", render);
    const relocated = join(root, "portable example", "docs");
    cpSync(docs, relocated, { recursive: true });
    const page = read(join(relocated, "DESIGN.html"));
    for (const item of [plan, second]) {
      const rel = "assets/" + item.id + "/plan.json";
      assert.ok(page.includes(rel));
      assert.deepEqual(JSON.parse(read(join(relocated, rel))), item);
    }

    // Reusing a template ID and revision must not make stale evidence valid.
    writeFileSync(input, JSON.stringify({ ...plan, title: "changed after validation" }));
    assert.match(JSON.parse(run("python3", feedback, 1).stderr).reason, /stale validation report/);
  });
}
