// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// SPDX-License-Identifier: MIT
// See script/LICENSE for the full license text.

import assert from "node:assert/strict";
import {
  chmodSync, existsSync, lstatSync, mkdirSync, mkdtempSync,
  readdirSync, readFileSync, readlinkSync, rmSync, symlinkSync, writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { spawnSync } from "node:child_process";
import test from "node:test";
import { checkTargetDirectory, formatInstallPlan, planInstall } from "../lib/install-plan.js";
import { planWorkspaceInstall } from "../lib/workspace-install.js";

const cli = resolve(import.meta.dirname, "../bin/cannbot.js");
const TOOLS = {
  claude: { configDirs: [".claude"], defaultConfigDir: ".claude" },
  codex: { configDirs: [".codex"], defaultConfigDir: ".codex", skillsDir: [".agents", "skills"] },
};

function makeSandbox(t) {
  const dir = mkdtempSync(join(tmpdir(), "cannbot-plan-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

function putFile(path, content) {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, typeof content === "string" ? content : JSON.stringify(content));
}

function snapshotTree(root) {
  if (!existsSync(root)) return null;
  const out = {};
  const walk = (dir, rel = "") => {
    for (const e of readdirSync(dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
      const abs = join(dir, e.name);
      const key = rel ? `${rel}/${e.name}` : e.name;
      const st = lstatSync(abs);
      if (st.isSymbolicLink()) out[key] = { type: "symlink", target: readlinkSync(abs) };
      else if (st.isDirectory()) { out[key] = { type: "dir" }; walk(abs, key); }
      else out[key] = { type: "file", content: readFileSync(abs, "utf8") };
    }
  };
  walk(root);
  return out;
}

const writeSkill = (dir, name, body = "Body.\n") =>
  putFile(join(dir, "SKILL.md"), `---\nname: ${name}\ndescription: Test.\n---\n${body}`);

function createPlugin(root, name = "demo-plugin", opts = {}) {
  const dir = join(root, name);
  const skills = opts.skills ?? [{ dir: "skills/alpha", name: "alpha" }];
  const agents = opts.agents ?? [];
  for (const s of skills) if (!s.missing) writeSkill(join(dir, s.dir), s.name, s.body);
  for (const a of agents) if (!a.missing) putFile(join(dir, a.path), `---\nname: ${a.name}\ndescription: Agent ${a.name}\n---\nBody\n`);
  putFile(join(dir, ".claude-plugin", "plugin.json"), {
    name, version: "1.2.3", description: "Test plugin",
    skills: skills.map((s) => s.dir), agents: agents.map((a) => a.path),
  });
  if (opts.agentsMd) putFile(join(dir, "AGENTS.md"), "# Instructions\n");
  if (opts.installDef) putFile(join(dir, "plugin-install.json"), opts.installDef);
  if (opts.sourcesDef) putFile(join(dir, "plugin-sources.json"), opts.sourcesDef);
  return dir;
}

const runCli = (args, env = {}) => spawnSync(process.execPath, [cli, ...args], {
  encoding: "utf8",
  env: { ...process.env, CANNBOT_SKIP_CODEX_PLUGIN_ADD: "1", CANNBOT_SKIP_DEPENDENCY_REPOS: "1", ...env },
});

test("dry-run classifies create/update/skip and never mutates non-existent or existing targets", (t) => {
  const sb = makeSandbox(t);
  const pluginDir = createPlugin(sb, "demo-plugin", {
    skills: [
      { dir: "skills/same", name: "same", body: "identical\n" },
      { dir: "skills/changed", name: "changed", body: "v2\n" },
      { dir: "skills/fresh", name: "fresh", body: "new\n" },
    ],
    agents: [{ path: "agents/reviewer.md", name: "reviewer" }],
    agentsMd: true,
  });

  const missingTarget = join(sb, "not-created");
  const clean = planInstall({ pluginId: "demo-plugin", tool: "claude", target: missingTarget, pluginDir, toolDirectories: TOOLS });
  assert.equal(clean.ok, true);
  assert.equal(clean.summary.conflict, 0);
  assert.ok(clean.operations.some((op) => op.kind === "directory" && op.action === "create" && op.path === "."));
  assert.ok(clean.operations.some((op) => op.kind === "agent" && op.action === "create" && op.path === ".claude/agents/reviewer.md"));
  assert.ok(clean.operations.some((op) => op.kind === "instructions" && op.action === "create" && op.path === "CLAUDE.md"));
  assert.equal(existsSync(missingTarget), false);
  assert.match(formatInstallPlan(clean), /\[DRY RUN\].*READY[\s\S]*no files were written or deleted/);

  const target = join(sb, "project");
  writeSkill(join(target, ".claude", "skills", "same"), "same", "identical\n");
  writeSkill(join(target, ".claude", "skills", "changed"), "changed", "v1\n");
  const before = snapshotTree(target);
  const plan = planInstall({ pluginId: "demo-plugin", tool: "claude", target, pluginDir, toolDirectories: TOOLS });
  const actions = new Map(plan.operations.map((op) => [op.path, op.action]));
  assert.equal(plan.ok, true);
  assert.equal(actions.get(".claude/skills/same"), "skip");
  assert.equal(actions.get(".claude/skills/changed"), "update");
  assert.equal(actions.get(".claude/skills/fresh"), "create");
  assert.deepEqual(snapshotTree(target), before);
});

test("preflight detects missing sources and duplicate skill/agent targets", (t) => {
  const sb = makeSandbox(t);
  const pluginDir = createPlugin(sb, "dup-plugin", {
    skills: [
      { dir: "skills/missing-one", name: "missing-one", missing: true },
      { dir: "skills/dup-a", name: "shared-name", body: "A\n" },
      { dir: "skills/dup-b", name: "shared-name", body: "B\n" },
    ],
    agents: [
      { path: "agents/missing.md", name: "missing", missing: true },
      { path: "agents/a1.md", name: "dup-agent" },
      { path: "agents/a2.md", name: "dup-agent" },
    ],
    installDef: { assets: ["nonexistent-asset"] },
  });
  const target = join(sb, "project");
  mkdirSync(target, { recursive: true });
  const before = snapshotTree(target);
  const plan = planInstall({ pluginId: "dup-plugin", tool: "claude", target, pluginDir, toolDirectories: TOOLS });
  assert.equal(plan.ok, false);
  const codes = new Set(plan.diagnostics.map((d) => d.code));
  for (const code of ["MISSING_SKILL_SOURCE", "DUPLICATE_SKILL_TARGET", "MISSING_AGENT_SOURCE", "DUPLICATE_AGENT_TARGET", "MISSING_PLUGIN_ASSET"]) {
    assert.ok(codes.has(code), `expected ${code}`);
  }
  assert.deepEqual(snapshotTree(target), before);
});

test("preflight detects symlink, file, non-empty dir, and ancestor conflicts in copy and symlink modes", (t) => {
  const sb = makeSandbox(t);
  const pluginDir = createPlugin(sb, "conflict-plugin", {
    skills: [
      { dir: "skills/sym-clash", name: "sym-clash" },
      { dir: "skills/file-clash", name: "file-clash" },
      { dir: "skills/nonempty-clash", name: "nonempty-clash" },
    ],
  });
  const target = join(sb, "project");
  const skillsDir = join(target, ".claude", "skills");
  mkdirSync(skillsDir, { recursive: true });
  mkdirSync(join(sb, "dummy"), { recursive: true });
  symlinkSync(join(sb, "dummy"), join(skillsDir, "sym-clash"), "dir");
  putFile(join(skillsDir, "file-clash"), "blocking file\n");
  putFile(join(skillsDir, "nonempty-clash", "notes.txt"), "user data\n");
  const before = snapshotTree(target);

  const plan = planInstall({ pluginId: "conflict-plugin", tool: "claude", target, pluginDir, toolDirectories: TOOLS });
  assert.equal(plan.ok, false);
  assert.equal(plan.summary.conflict, 3);
  const codes = new Set(plan.diagnostics.map((d) => d.code));
  for (const code of ["SKILL_SYMLINK_CONFLICT", "SKILL_PATH_CONFLICT", "SKILL_NONEMPTY_CONFLICT"]) assert.ok(codes.has(code));
  assert.deepEqual(snapshotTree(target), before);

  const ancTarget = join(sb, "anc-project");
  putFile(join(ancTarget, ".claude"), "not a dir\n");
  assert.ok(planInstall({ pluginId: "conflict-plugin", tool: "claude", target: ancTarget, pluginDir, toolDirectories: TOOLS })
    .diagnostics.some((d) => d.code === "PATH_ANCESTOR_CONFLICT"));

  const repo = join(sb, "repo");
  const srcPlugin = createPlugin(join(repo, "plugins-official"), "sym-plugin", {
    skills: [{ dir: "skills/local-s", name: "local-s" }],
    sourcesDef: { skillsRepository: ".", skillInstallMode: "symlink", skills: [] },
  });
  const symTarget = join(sb, "sym-project");
  writeSkill(join(symTarget, ".claude", "skills", "local-s"), "local-s", "copied\n");
  const symBefore = snapshotTree(symTarget);
  const symPlan = planInstall({ pluginId: "sym-plugin", tool: "claude", target: symTarget, sourceRoot: repo, pluginDir: srcPlugin, toolDirectories: TOOLS });
  assert.equal(symPlan.ok, false);
  assert.ok(symPlan.diagnostics.some((d) => d.code === "SKILL_PATH_CONFLICT"));
  assert.deepEqual(snapshotTree(symTarget), symBefore);
});

test("target validation, initializeBefore cycles, dependencies, and Codex marketplace preflight", (t) => {
  const sb = makeSandbox(t);
  const fileTarget = join(sb, "a-file");
  putFile(fileTarget, "hello\n");
  assert.equal(checkTargetDirectory(fileTarget).diagnostics[0].code, "TARGET_NOT_DIRECTORY");
  assert.equal(checkTargetDirectory(join(fileTarget, "child")).diagnostics[0].code, "TARGET_PARENT_NOT_DIRECTORY");
  if (process.platform !== "win32" && process.getuid?.() !== 0) {
    const roDir = join(sb, "readonly");
    mkdirSync(roDir, { recursive: true });
    chmodSync(roDir, 0o555);
    try { assert.equal(checkTargetDirectory(roDir).diagnostics[0].code, "TARGET_NOT_WRITABLE"); } finally { chmodSync(roDir, 0o755); }
  }

  const repo = join(sb, "repo");
  createPlugin(join(repo, "plugins-official"), "plug-a", { skills: [{ dir: "skills/sa", name: "sa" }], installDef: { initializeBefore: ["plug-b"] } });
  createPlugin(join(repo, "plugins-official"), "plug-b", { skills: [{ dir: "skills/sb", name: "sb" }], installDef: { initializeBefore: ["plug-a"] } });
  const target = join(sb, "project");
  mkdirSync(target, { recursive: true });
  assert.ok(planInstall({ pluginId: "plug-a", tool: "claude", target, sourceRoot: repo, toolDirectories: TOOLS }).diagnostics.some((d) => d.code === "INITIALIZE_BEFORE_CYCLE"));

  const depPlugin = createPlugin(sb, "dep-plugin", {
    skills: [{ dir: "skills/sd", name: "sd" }],
    installDef: {
      dependencies: [
        { name: "req-dep", repository: "https://example.invalid/req.git", required: true, expose: "../escape" },
        { name: "dup1", repository: "https://example.invalid/d1.git", expose: "shared-link" },
        { name: "dup2", repository: "https://example.invalid/d2.git", expose: "shared-link" },
      ],
    },
  });
  mkdirSync(join(target, ".cannbot", "dependencies", "dep-plugin", "req-dep"), { recursive: true });
  const prevSkip = process.env.CANNBOT_SKIP_DEPENDENCY_REPOS;
  delete process.env.CANNBOT_SKIP_DEPENDENCY_REPOS;
  t.after(() => { if (prevSkip !== undefined) process.env.CANNBOT_SKIP_DEPENDENCY_REPOS = prevSkip; });
  const depCodes = new Set(planInstall({ pluginId: "dep-plugin", tool: "claude", target, pluginDir: depPlugin, toolDirectories: TOOLS }).diagnostics.map((d) => d.code));
  for (const code of ["INVALID_DEPENDENCY_EXPOSE", "DUPLICATE_DEPENDENCY_EXPOSE", "DEPENDENCY_NOT_GIT_REPO"]) assert.ok(depCodes.has(code));

  const fakeHome = join(sb, "home");
  putFile(join(fakeHome, ".agents", "plugins", "marketplace.json"), "{bad-json");
  const mktRes = runCli(["install", "dep-plugin", "--tool", "codex", "--target", target, "--plugin-dir", depPlugin, "--dry-run", "--json"], { HOME: fakeHome });
  assert.equal(mktRes.status, 1);
  assert.ok(JSON.parse(mktRes.stdout).diagnostics.some((d) => d.code === "INVALID_CODEX_MARKETPLACE"));
});

test("workspace plugin dry-run plans create/update/skip/conflict without mutations", (t) => {
  const sb = makeSandbox(t);
  const pluginDir = join(sb, "ws-plugin");
  putFile(join(pluginDir, ".claude-plugin", "plugin.json"), { name: "ws-plugin", version: "1.0.0" });
  putFile(join(pluginDir, "same.txt"), "same\n");
  putFile(join(pluginDir, "changed.txt"), "v2\n");
  putFile(join(pluginDir, "keep.txt"), "template\n");
  putFile(join(pluginDir, "fresh.txt"), "new\n");
  putFile(join(pluginDir, ".claude", "settings.json"), { hooks: { PreToolUse: [{ matcher: "Write", hooks: [{ type: "command", command: "echo hi" }] }] } });
  putFile(join(pluginDir, "plugin-install.json"), {
    workspace: { tools: ["claude"], files: ["same.txt", "changed.txt", "fresh.txt"], preserve: ["keep.txt"], directories: ["out-dir"], claudeSettings: ".claude/settings.json" },
  });
  const target = join(sb, "ws-target");
  putFile(join(target, "same.txt"), "same\n");
  putFile(join(target, "changed.txt"), "v1\n");
  putFile(join(target, "keep.txt"), "user-custom\n");
  const before = snapshotTree(target);

  const wsPlan = planWorkspaceInstall(pluginDir, target, "claude");
  assert.equal(wsPlan.diagnostics.length, 0);
  const actions = new Map(wsPlan.operations.map((op) => [op.path, op.action]));
  assert.deepEqual([actions.get("same.txt"), actions.get("keep.txt"), actions.get("changed.txt"), actions.get("fresh.txt"), actions.get("out-dir"), actions.get(".claude/settings.json")],
    ["skip", "skip", "update", "create", "create", "create"]);
  assert.deepEqual(snapshotTree(target), before);

  symlinkSync(join(pluginDir, "fresh.txt"), join(target, "fresh.txt"));
  assert.ok(planWorkspaceInstall(pluginDir, target, "claude").diagnostics.some((d) => d.code === "WORKSPACE_PATH_CONFLICT"));
});

test("CLI --dry-run and --dry-run --json end-to-end exit codes, schema, and zero mutations", (t) => {
  const sb = makeSandbox(t);
  const pluginDir = createPlugin(sb, "cli-plugin", { skills: [{ dir: "skills/s1", name: "s1" }], agentsMd: true });
  const target = join(sb, "cli-target");

  const textRes = runCli(["install", "cli-plugin", "--tool", "claude", "--target", target, "--plugin-dir", pluginDir, "--dry-run"]);
  assert.equal(textRes.status, 0, textRes.stderr);
  assert.match(textRes.stdout, /\[DRY RUN\] Installation plan for cli-plugin@1\.2\.3 \(claude\) — READY/);
  assert.equal(existsSync(target), false);

  const jsonRes = runCli(["install", "cli-plugin", "--tool", "claude", "--target", target, "--plugin-dir", pluginDir, "--dry-run", "--json"]);
  assert.equal(jsonRes.status, 0, jsonRes.stderr);
  const parsed = JSON.parse(jsonRes.stdout);
  assert.equal(parsed.schemaVersion, 1);
  assert.equal(parsed.dryRun, true);
  assert.equal(parsed.ok, true);
  assert.ok(parsed.summary.create >= 3);
  assert.equal(existsSync(target), false);

  putFile(join(target, ".claude", "skills", "s1"), "blocking file\n");
  const before = snapshotTree(target);
  const badRes = runCli(["install", "cli-plugin", "--tool", "claude", "--target", target, "--plugin-dir", pluginDir, "--dry-run", "--json"]);
  assert.equal(badRes.status, 1);
  assert.equal(JSON.parse(badRes.stdout).ok, false);
  assert.ok(JSON.parse(badRes.stdout).diagnostics.some((d) => d.code === "SKILL_PATH_CONFLICT"));
  assert.deepEqual(snapshotTree(target), before);

  const missingRes = runCli(["install", "does-not-exist", "--tool", "claude", "--target", target, "--source", sb, "--dry-run", "--json"]);
  assert.equal(missingRes.status, 1);
  assert.ok(JSON.parse(missingRes.stdout).diagnostics.some((d) => d.code === "MISSING_PLUGIN_DIR"));

  const invalidFlag = runCli(["install", "cli-plugin", "--tool", "claude", "--target", target, "--plugin-dir", pluginDir, "--json"]);
  assert.equal(invalidFlag.status, 1);
  assert.match(invalidFlag.stderr, /--json is only supported with --dry-run/);
});
