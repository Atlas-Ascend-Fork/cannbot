// Copyright (c) 2026 CANNBot contributors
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
import { formatDoctorReport, runDoctor } from "../lib/doctor.js";

const cliPath = resolve(import.meta.dirname, "../bin/cannbot.js");
const gitEnv = {
  ...process.env,
  GIT_AUTHOR_NAME: "tester", GIT_AUTHOR_EMAIL: "tester@example.com",
  GIT_COMMITTER_NAME: "tester", GIT_COMMITTER_EMAIL: "tester@example.com",
};

function makeSandbox(t) {
  const dir = mkdtempSync(join(tmpdir(), "cannbot-doctor-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

function putFile(path, content, mode = null) {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, typeof content === "string" ? content : `${JSON.stringify(content, null, 2)}\n`);
  if (mode !== null && process.platform !== "win32") chmodSync(path, mode);
}

function git(cwd, ...args) {
  const res = spawnSync("git", ["-C", cwd, ...args], { encoding: "utf8", env: gitEnv });
  assert.equal(res.status, 0, res.stdout + res.stderr);
  return res.stdout.trim();
}

function initRepo(dir, files) {
  mkdirSync(dir, { recursive: true });
  git(dir, "init", "-b", "master");
  for (const [rel, content] of Object.entries(files)) putFile(join(dir, rel), content);
  git(dir, "add", ".");
  git(dir, "commit", "-m", "init");
  return git(dir, "rev-parse", "HEAD");
}

function snapshotTree(root) {
  if (!existsSync(root)) return null;
  const out = {};
  const walk = (dir, rel = "") => {
    for (const e of readdirSync(dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
      const abs = join(dir, e.name), key = rel ? `${rel}/${e.name}` : e.name, st = lstatSync(abs);
      if (st.isSymbolicLink()) out[key] = { type: "symlink", target: readlinkSync(abs) };
      else if (st.isDirectory()) { out[key] = { type: "dir" }; walk(abs, key); }
      else out[key] = { type: "file", content: readFileSync(abs, "utf8") };
    }
  };
  walk(root);
  return out;
}

const runCli = (args, env = {}) => spawnSync(process.execPath, [cliPath, ...args], { encoding: "utf8", env: { ...process.env, ...env } });

test("healthy installation passes all checks, produces JSON/text output, and mutates nothing", (t) => {
  const sb = makeSandbox(t), fakeHome = join(sb, "home"), project = join(sb, "project");
  const skillsRepo = join(sb, "skills-src");
  const skillsCommit = initRepo(skillsRepo, { "demo-skill/SKILL.md": "---\nname: demo-skill\ndescription: Demo\n---\nBody\n" });

  mkdirSync(join(project, ".claude", "skills"), { recursive: true });
  symlinkSync(join(skillsRepo, "demo-skill"), join(project, ".claude", "skills", "demo-skill"), "dir");
  putFile(join(project, ".claude", "agents", "helper.md"), "---\nname: helper\ndescription: Helper\n---\n");
  putFile(join(project, "CLAUDE.md"), "<!-- cannbot:demo:start -->\nhi\n<!-- cannbot:demo:end -->\n");
  putFile(join(project, ".cannbot", "plugins", "demo", "hooks", "start.sh"), "#!/bin/sh\nexit 0\n", 0o755);
  putFile(join(project, ".claude", "hooks", "guard.js"), "process.exit(0);\n", 0o644);
  putFile(join(project, ".claude", "settings.json"), {
    hooks: {
      SessionStart: [{ matcher: "startup", hooks: [{ type: "command", command: `"${join(project, ".cannbot/plugins/demo/hooks/start.sh")}"` }] }],
      PreToolUse: [{ matcher: "Write", hooks: [{ type: "command", command: "node", args: ["${CLAUDE_PROJECT_DIR}/.claude/hooks/guard.js"] }] }],
    },
  });
  putFile(join(project, ".cannbot", "settings.json"), { version: 2, mode: "interactive", plugins: {} });

  const depRoot = join(project, ".cannbot", "dependencies", "demo");
  const depSeed = join(sb, "dep-seed");
  const depSha = initRepo(depSeed, { "README.md": "ok\n" }).slice(0, 12);
  const revDir = join(depRoot, ".shared", "dep-a", `rev-${depSha}`);
  mkdirSync(dirname(revDir), { recursive: true });
  git(sb, "clone", "--quiet", depSeed, revDir);
  symlinkSync(`.shared/dep-a/rev-${depSha}`, join(depRoot, "dep-a"), "dir");

  putFile(join(project, ".claude", "cannbot-plugin.json"), {
    schemaVersion: 2,
    plugins: [{
      plugin: "demo", tool: "claude",
      source: { kind: "repository", revisions: { "cannbot-skills": { selection: "local-path", path: skillsRepo, commit: skillsCommit, dirty: false } } },
      skills: [".claude/skills/demo-skill"], agents: [".claude/agents/helper.md"], instructions: "CLAUDE.md",
      assets: ".cannbot/plugins/demo", settings: ".cannbot/settings.json",
      hookSettings: ".claude/settings.json", dependencies: [".cannbot/dependencies/demo/dep-a"],
    }],
  });

  const before = snapshotTree(project);
  const report = runDoctor({ projectDir: project, homeDir: fakeHome });
  assert.equal(report.ok, true, JSON.stringify(report.issues, null, 2));
  assert.equal(report.severity, "ok");
  assert.equal(report.issues.length, 0);
  assert.ok(report.checks.length === 4 && report.checks.every((c) => c.severity === "ok"));
  assert.match(formatDoctorReport(report), /CANNBot Doctor — OK/);
  assert.deepEqual(snapshotTree(project), before);

  const cliRes = runCli(["doctor", "--project-dir", project, "--json"], { HOME: fakeHome });
  assert.equal(cliRes.status, 0, cliRes.stderr);
  const parsed = JSON.parse(cliRes.stdout);
  assert.equal(parsed.ok, true);
  assert.equal(parsed.summary.errors, 0);
  assert.deepEqual(snapshotTree(project), before);
});

test("installation check detects broken symlinks, missing SKILL.md, corrupt entries, and tool filtering", (t) => {
  const sb = makeSandbox(t), fakeHome = join(sb, "home"), project = join(sb, "project");
  mkdirSync(join(project, ".claude", "skills", "no-manifest"), { recursive: true });
  symlinkSync(join(sb, "missing-skill-target"), join(project, ".claude", "skills", "dangling"), "dir");
  putFile(join(project, ".claude", "skills", "not-a-dir"), "corrupt\n");
  putFile(join(project, ".claude", "skills", "bad-fm", "SKILL.md"), "# Missing frontmatter\n");
  putFile(join(project, ".claude", "cannbot-plugin.json"), "{not-json");
  putFile(join(project, ".cannbot", "plugins", "broken-plugin", ".claude-plugin", "plugin.json"), "{bad");
  putFile(join(project, ".dsh", "skills", "good", "SKILL.md"), "---\nname: good\ndescription: ok\n---\n");

  const claudeOnly = runDoctor({ projectDir: project, homeDir: fakeHome, tool: "claude" });
  assert.equal(claudeOnly.ok, false);
  const codes = new Set(claudeOnly.issues.map((i) => i.code));
  for (const expected of ["BROKEN_SKILL_SYMLINK", "MISSING_SKILL_MANIFEST", "CORRUPT_SKILL_ENTRY", "INVALID_SKILL_FRONTMATTER", "INVALID_INSTALL_REGISTRY", "INVALID_PLUGIN_MANIFEST"]) {
    assert.ok(codes.has(expected), `expected ${expected}, got ${[...codes]}`);
  }
  assert.equal(runDoctor({ projectDir: project, homeDir: fakeHome, tool: "dsh" }).issues.filter((i) => i.tool === "dsh").length, 0);
  assert.ok(runDoctor({ projectDir: project, homeDir: fakeHome, tool: "codearts" }).issues.some((i) => i.code === "TOOL_NOT_INSTALLED" && i.severity === "warn"));
  const missingDir = runDoctor({ projectDir: join(sb, "nonexistent"), homeDir: fakeHome });
  assert.equal(missingDir.ok, false);
  assert.ok(missingDir.issues.some((i) => i.code === "TARGET_DIR_INVALID"));
});

test("shared revisions and git skill source drift audit detects broken links, orphans, HEAD drift, and dirty trees", (t) => {
  const sb = makeSandbox(t), fakeHome = join(sb, "home"), project = join(sb, "project");
  const depRoot = join(project, ".cannbot", "dependencies", "demo");
  const seed = join(sb, "dep-seed");
  const sha1 = initRepo(seed, { "a.txt": "v1\n" }).slice(0, 12);
  const activeRev = join(depRoot, ".shared", "dep-ok", `rev-${sha1}`);
  mkdirSync(dirname(activeRev), { recursive: true });
  git(sb, "clone", "--quiet", seed, activeRev);
  putFile(join(activeRev, "a.txt"), "v2\n");
  git(activeRev, "add", "a.txt");
  git(activeRev, "commit", "-m", "advance");
  putFile(join(activeRev, "untracked.txt"), "dirty\n");
  symlinkSync(`.shared/dep-ok/rev-${sha1}`, join(depRoot, "dep-ok"), "dir");

  mkdirSync(join(depRoot, ".shared", "dep-ok", "rev-000000000000"), { recursive: true });
  mkdirSync(join(depRoot, ".shared", "dep-ok", ".tmp-12345"), { recursive: true });
  symlinkSync(".shared/dep-broken/rev-deadbeef1234", join(depRoot, "dep-broken"), "dir");

  const projectCache = join(depRoot, ".shared", "dep-ok", "0123456789abcdef");
  mkdirSync(join(projectCache, "rev-" + "a".repeat(40)), { recursive: true });
  mkdirSync(join(projectCache, ".tmp-project"), { recursive: true });
  const issues = runDoctor({ projectDir: project, homeDir: fakeHome }).issues;
  assert.equal(issues.filter((issue) => issue.code === "ORPHAN_SHARED_REV").length, 1);
  assert.ok(issues.some((issue) => issue.code === "STALE_SHARED_TMP_DIR" && issue.path.endsWith(".tmp-project")));

  const skillsRepo = join(sb, "local-skills");
  const initialCommit = initRepo(skillsRepo, { "s1/SKILL.md": "---\nname: s1\ndescription: s1\n---\nv1\n" });
  mkdirSync(join(project, ".claude", "skills"), { recursive: true });
  symlinkSync(join(skillsRepo, "s1"), join(project, ".claude", "skills", "s1"), "dir");
  putFile(join(project, ".claude", "cannbot-plugin.json"), {
    schemaVersion: 2,
    plugins: [
      { plugin: "demo", tool: "claude", source: { kind: "repository", revisions: { "cannbot-skills": { selection: "local-path", path: skillsRepo, commit: initialCommit } } }, skills: [".claude/skills/s1"] },
      { plugin: "ghost", tool: "claude", source: { kind: "repository", revisions: { "cannbot-skills": { selection: "local-path", path: join(sb, "deleted-repo"), commit: initialCommit } } }, skills: [] },
    ],
  });
  putFile(join(skillsRepo, "s1/SKILL.md"), "---\nname: s1\ndescription: s1\n---\nv2\n");
  git(skillsRepo, "add", ".");
  git(skillsRepo, "commit", "-m", "drift");
  putFile(join(skillsRepo, "local-edit.txt"), "uncommitted\n");

  const codes = new Set(runDoctor({ projectDir: project, homeDir: fakeHome }).issues.map((i) => i.code));
  for (const expected of ["BROKEN_SHARED_REV_LINK", "ORPHAN_SHARED_REV", "STALE_SHARED_TMP_DIR", "SHARED_REV_HEAD_MISMATCH", "SHARED_REV_DIRTY", "SKILL_SOURCE_HEAD_DRIFT", "SKILL_SOURCE_DIRTY", "MISSING_SKILL_SOURCE_REPO"]) {
    assert.ok(codes.has(expected), `expected ${expected}, got ${[...codes]}`);
  }
});

test("hooks, settings, and runtime environment checks validate JSON, permissions, Node version, and git", (t) => {
  const sb = makeSandbox(t), fakeHome = join(sb, "home"), project = join(sb, "project");
  const nonExecHook = join(project, ".claude", "hooks", "direct.sh");
  putFile(nonExecHook, "#!/bin/sh\nexit 0\n", 0o644);
  putFile(join(project, ".claude", "settings.json"), {
    hooks: {
      SessionStart: [
        { matcher: "startup", hooks: [{ type: "command", command: `"${nonExecHook}"` }] },
        { matcher: "resume", hooks: [{ type: "command", command: "bash ${CLAUDE_PROJECT_DIR}/.claude/hooks/missing.sh" }] },
        { matcher: "clear", hooks: [{ type: "command", command: "\"${CLAUDE_PLUGIN_ROOT}/hooks/unexpanded.sh\"" }] },
      ],
    },
  });
  putFile(join(project, ".codex", "hooks.json"), "{invalid-json");
  putFile(join(project, ".cannbot", "settings.json"), "[]");
  putFile(join(project, ".opencode", "plugin", "permission-guard.js"), "export default {};\n");
  putFile(join(project, ".opencode", "cannbot-plugin.json"), {
    schemaVersion: 2,
    plugins: [{ plugin: "oc", tool: "opencode", skills: [], hookSettings: ".opencode/plugin/permission-guard.js" }],
  });

  const report = runDoctor({
    projectDir: project, homeDir: fakeHome, nodeVersion: "18.19.0",
    gitRunner: () => ({ status: 1, stdout: "", stderr: "not found" }),
  });
  assert.equal(report.ok, false);
  const codes = new Set(report.issues.map((i) => i.code));
  for (const expected of ["MISSING_HOOK_SCRIPT", "UNRESOLVED_HOOK_VARIABLE", "INVALID_SETTINGS_JSON", "UNSUPPORTED_NODE_VERSION", "GIT_UNAVAILABLE"]) {
    assert.ok(codes.has(expected), `expected ${expected}, got ${[...codes]}`);
  }
  if (process.platform !== "win32") assert.ok(codes.has("HOOK_SCRIPT_NOT_EXECUTABLE"));
  assert.ok(!report.issues.some((i) => i.path === ".opencode/plugin/permission-guard.js"));
});

test("CLI supports --scope user, --strict exit codes, help text, and rejects invalid arguments", (t) => {
  const sb = makeSandbox(t), fakeHome = join(sb, "home"), project = join(sb, "project");
  mkdirSync(join(project, ".shared", "rev-orphan01"), { recursive: true });

  const warnOk = runCli(["doctor", "--project-dir", project, "--json"], { HOME: fakeHome });
  assert.equal(warnOk.status, 0, warnOk.stderr);
  assert.deepEqual([JSON.parse(warnOk.stdout).severity, JSON.parse(warnOk.stdout).ok], ["warn", true]);

  const strictFail = runCli(["doctor", "--project-dir", project, "--strict", "--json"], { HOME: fakeHome });
  assert.equal(strictFail.status, 1);
  assert.deepEqual([JSON.parse(strictFail.stdout).ok, JSON.parse(strictFail.stdout).strict], [false, true]);

  putFile(join(fakeHome, ".claude", "settings.json"), "{broken");
  putFile(join(fakeHome, ".agents", "plugins", "marketplace.json"), {
    name: "personal", plugins: [{ name: "missing-p", source: { source: "local", path: "./plugins/missing-p" } }],
  });
  const userScope = runCli(["doctor", "--scope", "user", "--json"], { HOME: fakeHome });
  assert.equal(userScope.status, 1);
  const userJson = JSON.parse(userScope.stdout);
  assert.equal(userJson.scope, "user");
  assert.ok(userJson.issues.some((i) => i.code === "INVALID_SETTINGS_JSON"));
  assert.ok(userJson.issues.some((i) => i.code === "MISSING_CODEX_PLUGIN"));

  const helpRes = runCli(["doctor", "--help"], { HOME: fakeHome });
  assert.equal(helpRes.status, 0);
  assert.match(helpRes.stdout, /cannbot doctor/);

  const conflictArgs = runCli(["doctor", "--scope", "user", "--project-dir", project], { HOME: fakeHome });
  assert.notEqual(conflictArgs.status, 0);
  assert.match(conflictArgs.stderr, /cannot be combined/);
  assert.notEqual(runCli(["doctor", "--scope", "global"], { HOME: fakeHome }).status, 0);
});
