// Copyright (c) 2026 CANNBot contributors
// SPDX-License-Identifier: MIT
// See script/LICENSE for the full license text.

import {
  accessSync, constants, existsSync, lstatSync, readdirSync,
  readFileSync, readlinkSync, realpathSync, statSync,
} from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from "node:path";
import { spawnSync } from "node:child_process";

const MIN_NODE_MAJOR = 20;
const REV_NAME_RE = /^rev-.+/;
const REV_SHA_RE = /^rev-([0-9a-f]{7,64})(?:-\d+)?$/i;
const SHARED_REV_LINK_RE = /\.shared[/\\].*rev-/i;
const INTERPRETERS = new Set([
  "node", "python", "python3", "bash", "sh", "zsh", "dash", "pwsh", "powershell", "ruby", "perl", "bun", "deno",
]);
const INLINE_FLAGS = new Set(["-c", "-e", "--eval", "-m", "-p"]);
const SCRIPT_EXT_RE = /\.(?:js|mjs|cjs|ts|py|sh|bash|zsh|cmd|ps1)$/i;

export const DEFAULT_TOOL_DIRECTORIES = Object.freeze({
  opencode: { configDirs: [".opencode"], defaultConfigDir: ".opencode", skillsDir: [".agents", "skills"] },
  codex: { configDirs: [".codex"], defaultConfigDir: ".codex", skillsDir: [".agents", "skills"] },
  claude: { configDirs: [".claude"], defaultConfigDir: ".claude" },
  trae: { configDirs: [".traecli", ".marscode", ".trae", ".trae-cn"], defaultConfigDir: ".trae" },
  dsh: { configDirs: [".dsh"], defaultConfigDir: ".dsh" },
  codearts: { configDirs: [".codeartsdoer"], defaultConfigDir: ".codeartsdoer" },
});

const isObj = (v) => Boolean(v) && typeof v === "object" && !Array.isArray(v);
const relPath = (root, cand) => {
  const r = relative(root, cand);
  return !r ? "." : (r === ".." || r.startsWith(`..${sep}`) || isAbsolute(r) ? cand : r);
};
const safeLstat = (p) => { try { return lstatSync(p); } catch (e) { return (e.code === "ENOENT" || e.code === "ENOTDIR") ? null : { error: e }; } };
const safeStat = (p) => { try { return statSync(p); } catch { return null; } };
const safeRealpath = (p) => { try { return realpathSync(p); } catch { return null; } };
const safeReaddir = (p) => { try { return readdirSync(p, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name)); } catch { return null; } };
const defaultGitRunner = (args) => spawnSync("git", args, { encoding: "utf8" });
const highestSeverity = (items) => (items.some((i) => i.severity === "error") ? "error" : items.some((i) => i.severity === "warn") ? "warn" : "ok");
const looksLikePath = (t) => t.includes("/") || t.includes("\\") || t.startsWith(".") || t.includes("$") || SCRIPT_EXT_RE.test(t);

function readJsonObject(path) {
  try {
    const parsed = JSON.parse(readFileSync(path, "utf8"));
    return isObj(parsed) ? { ok: true, value: parsed } : { ok: false, reason: "JSON root must be an object" };
  } catch (e) {
    return { ok: false, reason: e instanceof SyntaxError ? `invalid JSON: ${e.message}` : `unreadable file: ${e.code || e.message}` };
  }
}

function gitText(gitRunner, repoDir, args) {
  const res = gitRunner(repoDir ? ["-C", repoDir, ...args] : args);
  return res && !res.error && res.status === 0 ? (res.stdout ?? "").trim() : null;
}

function tokenizeCommand(command) {
  const tokens = [];
  let cur = "", quote = null, active = false;
  for (let i = 0; i < command.length; i += 1) {
    const ch = command[i];
    if (quote === "'") { if (ch === "'") quote = null; else cur += ch; continue; }
    if (quote === '"') {
      if (ch === "\\" && ['"', "\\", "$", "`"].includes(command[i + 1])) cur += command[++i];
      else if (ch === '"') quote = null;
      else cur += ch;
      continue;
    }
    if (ch === "'" || ch === '"') { quote = ch; active = true; continue; }
    if (ch === "\\" && i + 1 < command.length) { cur += command[++i]; active = true; continue; }
    if (/\s/.test(ch)) { if (active) { tokens.push(cur); cur = ""; active = false; } continue; }
    cur += ch;
    active = true;
  }
  if (active) tokens.push(cur);
  return tokens;
}

function extractHookScript(hook) {
  const command = typeof hook?.command === "string" ? hook.command.trim() : "";
  if (!command) return { kind: "empty" };
  const tokens = [...tokenizeCommand(command), ...(Array.isArray(hook?.args) ? hook.args.map(String) : [])];
  let i = 0;
  while (i < tokens.length && /^[A-Za-z_][A-Za-z0-9_]*=/.test(tokens[i])) i += 1;
  if (i < tokens.length && basename(tokens[i]) === "env") {
    for (i += 1; i < tokens.length && (tokens[i].startsWith("-") || /^[A-Za-z_][A-Za-z0-9_]*=/.test(tokens[i])); i += 1);
  }
  if (i >= tokens.length) return { kind: "empty" };
  const exe = tokens[i];
  if (INTERPRETERS.has(basename(exe).replace(/\.exe$/i, "").toLowerCase())) {
    for (let j = i + 1; j < tokens.length; j += 1) {
      const arg = tokens[j];
      if (INLINE_FLAGS.has(arg)) return { kind: "inline" };
      if (arg === "--") return tokens[j + 1] && looksLikePath(tokens[j + 1]) ? { kind: "interpreted", rawScript: tokens[j + 1] } : { kind: "inline" };
      if (!arg.startsWith("-")) return looksLikePath(arg) ? { kind: "interpreted", rawScript: arg } : { kind: "command" };
    }
    return { kind: "inline" };
  }
  return (exe.includes("/") || exe.includes("\\") || exe.startsWith(".") || exe.includes("$")) ? { kind: "direct", rawScript: exe } : { kind: "command" };
}

function expandHookPath(rawScript, baseDir, userHome) {
  if (/\$\{?CLAUDE_PLUGIN_ROOT\}?/.test(rawScript)) return { unresolved: "CLAUDE_PLUGIN_ROOT" };
  const expanded = rawScript
    .replaceAll("${CLAUDE_PROJECT_DIR}", baseDir).replace(/\$CLAUDE_PROJECT_DIR(?![A-Za-z0-9_])/g, baseDir)
    .replaceAll("${HOME}", userHome).replace(/\$HOME(?![A-Za-z0-9_])/g, userHome);
  const leftover = expanded.match(/\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?/);
  return leftover ? { unresolved: leftover[1] } : { path: isAbsolute(expanded) ? resolve(expanded) : resolve(baseDir, expanded) };
}

function checkEnvironment(nodeVersion, gitRunner, rep) {
  const major = Number.parseInt(String(nodeVersion).replace(/^v/i, "").split(".")[0], 10);
  const nodeSupported = Number.isInteger(major) && major >= MIN_NODE_MAJOR;
  if (!nodeSupported) rep.error("UNSUPPORTED_NODE_VERSION", `Node.js >= ${MIN_NODE_MAJOR} is required; found ${nodeVersion}`, { hint: `Upgrade Node.js to version ${MIN_NODE_MAJOR} or newer.` });
  const gitVersion = gitText(gitRunner, null, ["--version"]);
  if (!gitVersion) rep.error("GIT_UNAVAILABLE", "git executable is not available in PATH", { hint: "Install git and ensure it is on PATH." });
  return { nodeVersion: String(nodeVersion), nodeSupported, gitAvailable: Boolean(gitVersion), gitVersion };
}

function checkSkillEntry(entryPath, baseDir, tool, rep, inspectedSkills) {
  const key = resolve(entryPath);
  if (inspectedSkills.has(key)) return;
  inspectedSkills.add(key);
  const rel = relPath(baseDir, entryPath);
  const lst = safeLstat(entryPath);
  if (!lst || lst.error) return rep.error("MISSING_REGISTERED_SKILL", `skill path is missing or inaccessible: ${rel}`, { path: rel, tool });
  if (lst.isSymbolicLink()) {
    const rawTarget = readlinkSync(entryPath);
    const st = safeStat(entryPath);
    if (!st) return rep.error("BROKEN_SKILL_SYMLINK", `broken skill symlink: ${rel} -> ${rawTarget}`, { path: rel, tool, hint: "Reinstall the plugin or restore the linked skill directory." });
    if (!st.isDirectory()) return rep.error("CORRUPT_SKILL_ENTRY", `skill symlink does not point to a directory: ${rel} -> ${rawTarget}`, { path: rel, tool });
  } else if (!lst.isDirectory()) return rep.error("CORRUPT_SKILL_ENTRY", `skill entry is not a directory: ${rel}`, { path: rel, tool });
  const manifestPath = join(entryPath, "SKILL.md");
  if (!safeStat(manifestPath)?.isFile()) return rep.error("MISSING_SKILL_MANIFEST", `skill directory is missing SKILL.md: ${rel}`, { path: rel, tool, hint: "Reinstall the owning plugin to restore SKILL.md." });
  try {
    if (!/^name:\s*([^\r\n]+)$/m.test(readFileSync(manifestPath, "utf8"))) {
      rep.warn("INVALID_SKILL_FRONTMATTER", `SKILL.md is missing frontmatter name: ${relPath(baseDir, manifestPath)}`, { path: relPath(baseDir, manifestPath), tool });
    }
  } catch (e) { rep.error("UNREADABLE_SKILL_MANIFEST", `cannot read SKILL.md (${e.code || e.message}): ${rel}`, { path: rel, tool }); }
}

function checkPluginManifest(pluginDir, baseDir, tool, rep) {
  const meta = tool ? { tool } : {};
  for (const dirName of [".claude-plugin", ".codex-plugin"]) {
    if (!safeLstat(join(pluginDir, dirName))) continue;
    const manifestPath = join(pluginDir, dirName, "plugin.json");
    const rel = relPath(baseDir, manifestPath);
    if (!safeStat(manifestPath)?.isFile()) { rep.error("MISSING_PLUGIN_MANIFEST", `plugin manifest is missing or invalid: ${rel}`, { path: rel, ...meta }); continue; }
    const loaded = readJsonObject(manifestPath);
    if (!loaded.ok || typeof loaded.value.name !== "string" || !loaded.value.name) {
      rep.error("INVALID_PLUGIN_MANIFEST", `invalid plugin manifest ${rel} (${loaded.ok ? "missing string name" : loaded.reason})`, { path: rel, ...meta });
    }
  }
}

function checkRegistryPlugin(record, baseDir, tool, rep, state) {
  const checkFile = (relEntry, sev, code, label) => {
    if (typeof relEntry !== "string" || !relEntry) return;
    const abs = resolve(baseDir, relEntry);
    if (!safeStat(abs)?.isFile()) rep[sev](code, `${label} is missing: ${relPath(baseDir, abs)}`, { path: relPath(baseDir, abs), tool });
  };
  for (const s of Array.isArray(record.skills) ? record.skills : []) if (typeof s === "string") checkSkillEntry(resolve(baseDir, s), baseDir, tool, rep, state.inspectedSkills);
  for (const a of Array.isArray(record.agents) ? record.agents : []) checkFile(a, "error", "MISSING_REGISTERED_AGENT", "registered agent file");
  if (typeof record.assets === "string" && record.assets && !safeStat(resolve(baseDir, record.assets))?.isDirectory()) {
    const rel = relPath(baseDir, resolve(baseDir, record.assets));
    rep.error("MISSING_PLUGIN_ASSETS", `registered plugin assets directory is missing: ${rel}`, { path: rel, tool });
  }
  checkFile(record.instructions, "warn", "MISSING_INSTRUCTIONS_FILE", "registered instructions file");
  for (const ws of Array.isArray(record.workspace) ? record.workspace : []) checkFile(ws, "warn", "MISSING_WORKSPACE_FILE", "registered workspace file");
  for (const depRel of Array.isArray(record.dependencies) ? record.dependencies : []) {
    if (typeof depRel !== "string" || !depRel) continue;
    const depPath = resolve(baseDir, depRel), lst = safeLstat(depPath), rel = relPath(baseDir, depPath);
    if (!lst || lst.error) rep.warn("MISSING_DEPENDENCY", `registered dependency path is missing: ${rel}`, { path: rel, tool });
    else if (lst.isSymbolicLink() && !safeStat(depPath) && !SHARED_REV_LINK_RE.test(readlinkSync(depPath))) {
      rep.error("BROKEN_DEPENDENCY_SYMLINK", `broken dependency symlink: ${rel} -> ${readlinkSync(depPath)}`, { path: rel, tool });
    }
  }
  if (typeof record.hookSettings === "string" && record.hookSettings) state.registryHookSettings.push({ path: resolve(baseDir, record.hookSettings), tool });
  if (typeof record.settings === "string" && record.settings) state.registryRuntimeSettings.push({ path: resolve(baseDir, record.settings), tool });
}

function checkInstallation(ctx, rep) {
  const { baseDir, userHome, scope, selectedTools, explicitTool, toolDirectories } = ctx;
  const state = {
    inspectedSkills: new Set(), inspectedSkillDirs: new Set(), discoveredRegistries: [],
    discoveredTools: [], activeSkillLinks: [], registryHookSettings: [], registryRuntimeSettings: [], pluginCount: 0,
  };

  for (const tool of selectedTools) {
    const layout = toolDirectories[tool];
    const configDirs = layout.configDirs.map((n) => join(baseDir, n)).filter((d) => safeLstat(d) !== null);
    const skillsDirs = (layout.skillsDir ? [join(baseDir, ...layout.skillsDir)] : configDirs.map((d) => join(d, "skills"))).filter((d) => safeLstat(d) !== null);
    if (!configDirs.length && !skillsDirs.length) {
      if (explicitTool) rep.warn("TOOL_NOT_INSTALLED", `no installation directory found for '${tool}' under ${baseDir}`, { path: layout.defaultConfigDir, tool, hint: `Run 'cannbot install <plugin> --tool ${tool}' first.` });
      continue;
    }
    state.discoveredTools.push(tool);
    for (const configDir of configDirs) {
      const cfgRel = relPath(baseDir, configDir);
      if (!safeStat(configDir)?.isDirectory()) { rep.error("CORRUPT_TOOL_DIR", `tool config path is broken or not a directory: ${cfgRel}`, { path: cfgRel, tool }); continue; }
      const regPath = join(configDir, "cannbot-plugin.json"), regLst = safeLstat(regPath);
      if (!regLst) continue;
      const regRel = relPath(baseDir, regPath);
      if (regLst.error || !safeStat(regPath)?.isFile()) { rep.error("INVALID_INSTALL_REGISTRY", `install registry is not a readable regular file: ${regRel}`, { path: regRel, tool }); continue; }
      const loaded = readJsonObject(regPath);
      if (!loaded.ok) rep.error("INVALID_INSTALL_REGISTRY", `invalid install registry ${regRel} (${loaded.reason})`, { path: regRel, tool });
      else if (loaded.value.schemaVersion !== 2 || !Array.isArray(loaded.value.plugins)) rep.warn("UNEXPECTED_REGISTRY_SCHEMA", `unexpected install registry schema in ${regRel}`, { path: regRel, tool });
      else {
        state.discoveredRegistries.push({ tool, path: regPath, plugins: loaded.value.plugins });
        for (const record of loaded.value.plugins) if (isObj(record)) { state.pluginCount += 1; checkRegistryPlugin(record, baseDir, tool, rep, state); }
      }
    }
    for (const skillsDir of skillsDirs) {
      const canonical = safeRealpath(skillsDir) ?? resolve(skillsDir);
      if (state.inspectedSkillDirs.has(canonical)) continue;
      state.inspectedSkillDirs.add(canonical);
      const sdRel = relPath(baseDir, skillsDir);
      if (!safeStat(skillsDir)?.isDirectory()) { rep.error("CORRUPT_SKILLS_DIR", `skills path is broken or not a directory: ${sdRel}`, { path: sdRel, tool }); continue; }
      const entries = safeReaddir(skillsDir);
      if (!entries) { rep.error("UNREADABLE_SKILLS_DIR", `cannot read skills directory: ${sdRel}`, { path: sdRel, tool }); continue; }
      for (const entry of entries) {
        if (entry.name.startsWith(".")) continue;
        const entryPath = join(skillsDir, entry.name);
        checkSkillEntry(entryPath, baseDir, tool, rep, state.inspectedSkills);
        if (safeLstat(entryPath)?.isSymbolicLink?.()) state.activeSkillLinks.push({ path: entryPath, rawTarget: readlinkSync(entryPath), realTarget: safeRealpath(entryPath), tool });
      }
    }
  }

  const pluginsDir = join(baseDir, ".cannbot", "plugins");
  if (safeLstat(pluginsDir)) {
    const pRel = relPath(baseDir, pluginsDir);
    if (!safeStat(pluginsDir)?.isDirectory()) rep.error("CORRUPT_PLUGINS_DIR", `plugin assets root is not a directory: ${pRel}`, { path: pRel });
    else for (const entry of safeReaddir(pluginsDir) ?? []) {
      if (entry.name.startsWith(".")) continue;
      const pDir = join(pluginsDir, entry.name), entryRel = relPath(baseDir, pDir);
      if (!safeStat(pDir)?.isDirectory()) { rep.error("CORRUPT_PLUGIN_DIR", `installed plugin entry is broken or not a directory: ${entryRel}`, { path: entryRel }); continue; }
      if (!(safeReaddir(pDir) ?? []).length) rep.warn("EMPTY_PLUGIN_DIR", `installed plugin directory is empty: ${entryRel}`, { path: entryRel });
      checkPluginManifest(pDir, baseDir, null, rep);
    }
  }

  if (selectedTools.includes("codex") && (scope === "user" || state.discoveredTools.includes("codex"))) {
    const mktPath = join(userHome, ".agents", "plugins", "marketplace.json");
    if (safeLstat(mktPath)) {
      const loaded = readJsonObject(mktPath);
      if (!loaded.ok || typeof loaded.value.name !== "string" || !loaded.value.name || !Array.isArray(loaded.value.plugins)) {
        rep.error("INVALID_CODEX_MARKETPLACE", `invalid Codex marketplace: ${mktPath}`, { path: mktPath, tool: "codex" });
      } else for (const item of loaded.value.plugins) {
        const localRel = item?.source?.source === "local" ? item?.source?.path : null;
        if (typeof localRel !== "string" || !localRel) continue;
        const nativeRoot = resolve(userHome, localRel);
        if (!safeStat(nativeRoot)?.isDirectory()) rep.error("MISSING_CODEX_PLUGIN", `Codex marketplace entry points to missing directory: ${nativeRoot}`, { path: nativeRoot, tool: "codex" });
        else checkPluginManifest(nativeRoot, userHome, "codex", rep);
      }
    }
  }

  return { ...state, details: { toolsChecked: selectedTools.length, toolsDetected: state.discoveredTools, pluginsRegistered: state.pluginCount, skillsInspected: state.inspectedSkills.size } };
}

function checkSharedRevisionsAndDrift(ctx, installInfo, gitAvailable, rep) {
  const { baseDir, gitRunner } = ctx;
  const { discoveredRegistries, activeSkillLinks } = installInfo;
  const referenced = new Set();
  let sharedRevisionLinks = 0, orphanRevisions = 0, gitSourcesAudited = 0;

  const inspectRevLink = (linkPath, rawTarget) => {
    sharedRevisionLinks += 1;
    const rel = relPath(baseDir, linkPath), realTarget = safeRealpath(linkPath);
    if (!realTarget) return rep.error("BROKEN_SHARED_REV_LINK", `broken .shared revision symlink: ${rel} -> ${rawTarget}`, { path: rel, hint: "Reinstall the plugin to recreate the shared revision checkout." });
    referenced.add(realTarget);
    const revMatch = basename(realTarget).match(REV_SHA_RE);
    if (!revMatch || !gitAvailable) return;
    const revRel = relPath(baseDir, realTarget);
    const head = gitText(gitRunner, realTarget, ["rev-parse", "HEAD"]);
    if (!head) return rep.warn("SHARED_REV_NOT_GIT", `shared revision directory is not a valid git repository: ${revRel}`, { path: revRel });
    if (!head.toLowerCase().startsWith(revMatch[1].toLowerCase())) rep.warn("SHARED_REV_HEAD_MISMATCH", `shared revision ${basename(realTarget)} HEAD drifted to ${head.slice(0, 12)}`, { path: revRel });
    if (gitText(gitRunner, realTarget, ["status", "--porcelain"])) rep.warn("SHARED_REV_DIRTY", `shared revision checkout has uncommitted changes: ${revRel}`, { path: revRel });
  };

  for (const link of activeSkillLinks) {
    if (link.realTarget) { for (let cur = link.realTarget; cur && dirname(cur) !== cur; cur = dirname(cur)) if (REV_NAME_RE.test(basename(cur))) referenced.add(cur); }
    else if (SHARED_REV_LINK_RE.test(link.rawTarget)) inspectRevLink(link.path, link.rawTarget);
  }
  for (const entry of safeReaddir(baseDir) ?? []) {
    if (entry.name.startsWith(".")) continue;
    const cand = join(baseDir, entry.name);
    if (!safeLstat(cand)?.isSymbolicLink?.()) continue;
    const rawTarget = readlinkSync(cand);
    if (/\.shared[/\\]/.test(rawTarget) || /\.cannbot[/\\]dependencies[/\\]/.test(rawTarget)) {
      const target = safeRealpath(cand);
      if (target) referenced.add(target);
      else if (SHARED_REV_LINK_RE.test(rawTarget)) inspectRevLink(cand, rawTarget);
    }
  }

  const sharedContainers = [join(baseDir, ".shared"), join(baseDir, ".cannbot", ".shared")].filter((d) => safeStat(d)?.isDirectory());
  const depsRoot = join(baseDir, ".cannbot", "dependencies");
  if (safeStat(depsRoot)?.isDirectory()) {
    for (const pluginEntry of safeReaddir(depsRoot) ?? []) {
      const pluginDepDir = join(depsRoot, pluginEntry.name);
      if (!safeStat(pluginDepDir)?.isDirectory()) continue;
      for (const child of safeReaddir(pluginDepDir) ?? []) {
        if (child.name === ".shared") continue;
        const childPath = join(pluginDepDir, child.name);
        if (safeLstat(childPath)?.isSymbolicLink?.() && SHARED_REV_LINK_RE.test(readlinkSync(childPath))) inspectRevLink(childPath, readlinkSync(childPath));
      }
      const pluginShared = join(pluginDepDir, ".shared");
      if (!safeStat(pluginShared)?.isDirectory()) continue;
      for (const depEntry of safeReaddir(pluginShared) ?? []) {
        const depShared = join(pluginShared, depEntry.name);
        if (!safeStat(depShared)?.isDirectory()) continue;
        if (REV_NAME_RE.test(depEntry.name)) { sharedContainers.push(pluginShared); break; }
        sharedContainers.push(depShared);
        // Source-keyed revisions belong to the project. Other tasks may use
        // them even when this target has no visible link to the revision.
        for (const key of safeReaddir(depShared) ?? []) {
          if (!key.isDirectory() || !/^[0-9a-f]{16}$/.test(key.name)) continue;
          const cache = join(depShared, key.name);
          for (const item of safeReaddir(cache) ?? []) {
            if (item.name.startsWith(".tmp-")) {
              const path = relPath(baseDir, join(cache, item.name));
              rep.warn("STALE_SHARED_TMP_DIR", `temporary directory in project cache: ${path}`, { path });
            }
          }
        }
      }
    }
  }

  const seenContainers = new Set();
  for (const container of sharedContainers) {
    const canonical = safeRealpath(container) ?? resolve(container);
    if (seenContainers.has(canonical)) continue;
    seenContainers.add(canonical);
    for (const entry of safeReaddir(container) ?? []) {
      const entryPath = join(container, entry.name), entryRel = relPath(baseDir, entryPath);
      if (entry.name.startsWith(".tmp-")) rep.warn("STALE_SHARED_TMP_DIR", `stale temporary directory left in .shared: ${entryRel}`, { path: entryRel });
      else if (REV_NAME_RE.test(entry.name) && !referenced.has(safeRealpath(entryPath) ?? resolve(entryPath))) {
        orphanRevisions += 1;
        rep.warn("ORPHAN_SHARED_REV", `unreferenced shared revision directory: ${entryRel}`, { path: entryRel, hint: "Remove obsolete rev-* directories after active workflows complete." });
      }
    }
  }

  if (gitAvailable) {
    const topCache = new Map(), recordedCommits = new Map(), recordedRepos = [], auditedRepos = new Set();
    const resolveRepoRoot = (dir) => {
      if (!topCache.has(dir)) {
        const top = gitText(gitRunner, dir, ["rev-parse", "--show-toplevel"]);
        topCache.set(dir, top ? (safeRealpath(top) ?? resolve(top)) : null);
      }
      return topCache.get(dir);
    };
    for (const reg of discoveredRegistries) {
      for (const record of reg.plugins) {
        const revs = record?.source?.revisions;
        if (!isObj(revs)) continue;
        const ss = revs["cannbot-skills"];
        if (isObj(ss) && typeof ss.path === "string" && ss.path) {
          const real = safeRealpath(ss.path);
          if (!real) rep.error("MISSING_SKILL_SOURCE_REPO", `recorded local skill source path does not exist: ${ss.path}`, { path: ss.path, tool: reg.tool });
          else { recordedCommits.set(real, { commit: ss.commit ?? null, tool: reg.tool }); recordedRepos.push(real); }
        } else if (isObj(ss) && typeof ss.commit === "string" && ss.commit) recordedCommits.set("kind:cannbot-skills", { commit: ss.commit, tool: reg.tool });
        if (typeof revs.cannbot === "string" && revs.cannbot) recordedCommits.set("kind:cannbot", { commit: revs.cannbot, tool: reg.tool });
      }
    }
    const auditGitRepo = (repoRoot, tool = null) => {
      if (!repoRoot || auditedRepos.has(repoRoot)) return;
      auditedRepos.add(repoRoot);
      gitSourcesAudited += 1;
      const head = gitText(gitRunner, repoRoot, ["rev-parse", "HEAD"]);
      const expected = recordedCommits.get(repoRoot)
        ?? (basename(repoRoot) === "cannbot-skills" ? recordedCommits.get("kind:cannbot-skills")
          : existsSync(join(repoRoot, "script", "bin", "cannbot.js")) ? recordedCommits.get("kind:cannbot") : null);
      const meta = { path: repoRoot, ...((tool || expected?.tool) ? { tool: tool ?? expected.tool } : {}) };
      if (expected?.commit && head && head !== expected.commit) {
        rep.warn("SKILL_SOURCE_HEAD_DRIFT", `git skill source HEAD drifted (${expected.commit.slice(0, 12)} -> ${head.slice(0, 12)}): ${repoRoot}`, { ...meta, hint: "Reinstall or check out the recorded revision if reproducible skills are required." });
      }
      if (gitText(gitRunner, repoRoot, ["status", "--porcelain"])) {
        rep.warn("SKILL_SOURCE_DIRTY", `git skill source has uncommitted changes: ${repoRoot}`, { ...meta, hint: "Commit or stash changes in the linked skill repository to eliminate drift." });
      }
    };
    for (const link of activeSkillLinks) if (link.realTarget) auditGitRepo(resolveRepoRoot(link.realTarget), link.tool);
    for (const repoPath of recordedRepos) auditGitRepo(resolveRepoRoot(repoPath), null);
  }
  return { sharedRevisionLinks, orphanRevisions, gitSourcesAudited };
}

function checkHookEntry(hook, event, rel, tool, baseDir, userHome, rep) {
  const meta = tool ? { tool } : {};
  const extracted = extractHookScript(hook);
  if (extracted.kind === "empty") { rep.warn("EMPTY_HOOK_COMMAND", `hooks.${event} in ${rel} has an empty hook command`, { path: rel, ...meta }); return 0; }
  if (extracted.kind !== "direct" && extracted.kind !== "interpreted") return 0;
  const expanded = expandHookPath(extracted.rawScript, baseDir, userHome);
  if (expanded.unresolved) { rep.warn("UNRESOLVED_HOOK_VARIABLE", `hooks.${event} references unresolved variable '$${expanded.unresolved}': ${extracted.rawScript}`, { path: rel, ...meta }); return 1; }
  const scriptPath = expanded.path, scriptRel = relPath(baseDir, scriptPath), st = safeStat(scriptPath);
  if (!st) { rep.error("MISSING_HOOK_SCRIPT", `hooks.${event} references missing script: ${scriptRel}`, { path: scriptRel, ...meta, hint: "Restore the missing hook script or update the settings file." }); return 1; }
  if (!st.isFile()) { rep.error("INVALID_HOOK_SCRIPT", `hooks.${event} target is not a regular file: ${scriptRel}`, { path: scriptRel, ...meta }); return 1; }
  const needExec = extracted.kind === "direct" && process.platform !== "win32";
  try { accessSync(scriptPath, needExec ? constants.X_OK : constants.R_OK); } catch {
    rep.error(needExec ? "HOOK_SCRIPT_NOT_EXECUTABLE" : "HOOK_SCRIPT_NOT_READABLE", `hooks.${event} script is not ${needExec ? "executable" : "readable"}: ${scriptRel}`,
      { path: scriptRel, ...meta, ...(needExec ? { hint: `Grant execute permission (chmod +x ${scriptRel}).` } : {}) });
  }
  return 1;
}

function checkHooksAndSettings(ctx, installInfo, rep) {
  const { baseDir, userHome, selectedTools, toolDirectories } = ctx;
  const hookCandidates = [], runtimeCandidates = [], seenFiles = new Set(), seenScripts = new Set();
  let configsChecked = 0, hookScriptsChecked = 0;

  const addFile = (list, p, tool) => { const k = resolve(p); if (!seenFiles.has(k)) { seenFiles.add(k); list.push({ path: p, tool }); } };
  const inspectStandaloneScript = (scriptPath, tool, label) => {
    const key = resolve(scriptPath);
    if (seenScripts.has(key)) return;
    seenScripts.add(key);
    hookScriptsChecked += 1;
    const rel = relPath(baseDir, scriptPath), meta = tool ? { tool } : {};
    if (!safeStat(scriptPath)?.isFile()) return rep.error("MISSING_HOOK_SCRIPT", `${label} is missing or broken: ${rel}`, { path: rel, ...meta });
    try { accessSync(scriptPath, constants.R_OK); } catch { rep.error("HOOK_SCRIPT_NOT_READABLE", `${label} is not readable: ${rel}`, { path: rel, ...meta }); }
  };

  for (const tool of selectedTools) {
    for (const dir of toolDirectories[tool].configDirs.map((n) => join(baseDir, n)).filter((d) => safeStat(d)?.isDirectory())) {
      if (tool === "claude") {
        for (const name of ["settings.json", "settings.local.json"]) if (safeLstat(join(dir, name))) addFile(hookCandidates, join(dir, name), tool);
      } else if ((tool === "codex" || tool === "trae") && safeLstat(join(dir, "hooks.json"))) {
        addFile(hookCandidates, join(dir, "hooks.json"), tool);
      } else if (tool === "opencode" && safeLstat(join(dir, "plugin", "permission-guard.js"))) {
        inspectStandaloneScript(join(dir, "plugin", "permission-guard.js"), tool, "OpenCode hook script");
      }
    }
  }
  for (const item of installInfo.registryHookSettings) {
    if (!item.path.endsWith(".json")) inspectStandaloneScript(item.path, item.tool, "registered hook script");
    else if (safeLstat(item.path)) addFile(hookCandidates, item.path, item.tool);
    else rep.warn("MISSING_HOOK_SETTINGS", `registered hook settings file is missing: ${relPath(baseDir, item.path)}`, { path: relPath(baseDir, item.path), tool: item.tool });
  }
  if (safeLstat(join(baseDir, ".cannbot", "settings.json"))) addFile(runtimeCandidates, join(baseDir, ".cannbot", "settings.json"), null);
  for (const item of installInfo.registryRuntimeSettings) if (safeLstat(item.path)) addFile(runtimeCandidates, item.path, item.tool);

  for (const { path: settingsPath, tool } of hookCandidates) {
    configsChecked += 1;
    const rel = relPath(baseDir, settingsPath), meta = tool ? { tool } : {}, lst = safeLstat(settingsPath);
    if (!lst || lst.error || !safeStat(settingsPath)?.isFile()) { rep.error("INVALID_SETTINGS_FILE", `settings path is broken or not a regular file: ${rel}`, { path: rel, ...meta }); continue; }
    const loaded = readJsonObject(settingsPath);
    if (!loaded.ok) { rep.error("INVALID_SETTINGS_JSON", `invalid settings JSON in ${rel} (${loaded.reason})`, { path: rel, ...meta }); continue; }
    const { hooks } = loaded.value;
    if (hooks === undefined) continue;
    if (!isObj(hooks)) { rep.error("INVALID_HOOKS_SCHEMA", `hooks field in ${rel} must be an object`, { path: rel, ...meta }); continue; }
    for (const [event, groups] of Object.entries(hooks)) {
      if (!Array.isArray(groups)) { rep.error("INVALID_HOOKS_SCHEMA", `hooks.${event} in ${rel} must be an array`, { path: rel, ...meta }); continue; }
      for (const group of groups) {
        const entries = Array.isArray(group?.hooks) ? group.hooks : (isObj(group) && "command" in group ? [group] : []);
        for (const hook of entries) if (isObj(hook) && (!hook.type || hook.type === "command")) hookScriptsChecked += checkHookEntry(hook, event, rel, tool, baseDir, userHome, rep);
      }
    }
  }

  for (const { path: runtimePath, tool } of runtimeCandidates) {
    configsChecked += 1;
    const rel = relPath(baseDir, runtimePath), meta = tool ? { tool } : {};
    if (!safeStat(runtimePath)?.isFile()) { rep.error("INVALID_SETTINGS_FILE", `runtime settings path is not a regular file: ${rel}`, { path: rel, ...meta }); continue; }
    const loaded = readJsonObject(runtimePath);
    if (!loaded.ok) rep.error("INVALID_SETTINGS_JSON", `invalid runtime settings JSON in ${rel} (${loaded.reason})`, { path: rel, ...meta });
    else if (loaded.value.plugins !== undefined && !isObj(loaded.value.plugins)) rep.error("INVALID_SETTINGS_SCHEMA", `runtime settings 'plugins' field in ${rel} must be an object`, { path: rel, ...meta });
  }
  return { configsChecked, hookScriptsChecked };
}

export function runDoctor(options = {}) {
  const toolDirectories = options.toolDirectories ?? DEFAULT_TOOL_DIRECTORIES;
  const scope = options.scope ?? "project";
  if (!["project", "user"].includes(scope)) throw new Error(`--scope must be 'user' or 'project': ${scope}`);
  const explicitTool = options.tool ?? null;
  if (explicitTool && !toolDirectories[explicitTool]) throw new Error(`--tool must be one of: ${Object.keys(toolDirectories).join(", ")}`);
  const userHome = resolve(options.homeDir ?? process.env.HOME ?? homedir());
  const baseDir = scope === "user" ? userHome : resolve(options.projectDir ?? process.cwd());
  const strict = Boolean(options.strict), nodeVersion = options.nodeVersion ?? process.versions.node;
  const gitRunner = options.gitRunner ?? defaultGitRunner;
  const selectedTools = explicitTool ? [explicitTool] : Object.keys(toolDirectories);

  const checks = [], issues = [];
  const runCheck = (id, title, executor) => {
    const checkIssues = [];
    const push = (severity, code, message, extra = {}) => { const n = { check: id, severity, code, message, ...extra }; checkIssues.push(n); issues.push(n); };
    const details = executor({ error: (c, m, e) => push("error", c, m, e), warn: (c, m, e) => push("warn", c, m, e) });
    checks.push({ id, title, severity: highestSeverity(checkIssues), issueCount: checkIssues.length, details });
    return details;
  };

  const envDetails = runCheck("environment", "Runtime environment", (r) => checkEnvironment(nodeVersion, gitRunner, r));
  if (!safeStat(baseDir)?.isDirectory()) {
    runCheck("installation", "Installation integrity", (r) => { r.error("TARGET_DIR_INVALID", `target directory does not exist or is not a directory: ${baseDir}`, { path: baseDir }); return { toolsChecked: 0, toolsDetected: [], pluginsRegistered: 0, skillsInspected: 0 }; });
    runCheck("shared-revisions", "Shared revisions & git drift", () => ({ sharedRevisionLinks: 0, orphanRevisions: 0, gitSourcesAudited: 0 }));
    runCheck("hooks-settings", "Hooks & settings configuration", () => ({ configsChecked: 0, hookScriptsChecked: 0 }));
  } else {
    const ctx = { baseDir, userHome, scope, selectedTools, explicitTool, toolDirectories, gitRunner };
    let installInfo;
    runCheck("installation", "Installation integrity", (r) => { installInfo = checkInstallation(ctx, r); return installInfo.details; });
    runCheck("shared-revisions", "Shared revisions & git drift", (r) => checkSharedRevisionsAndDrift(ctx, installInfo, envDetails.gitAvailable, r));
    runCheck("hooks-settings", "Hooks & settings configuration", (r) => checkHooksAndSettings(ctx, installInfo, r));
  }

  const errors = issues.filter((i) => i.severity === "error").length;
  const warnings = issues.filter((i) => i.severity === "warn").length;
  const severity = errors > 0 ? "error" : warnings > 0 ? "warn" : "ok";
  const countBy = (sev) => checks.filter((c) => c.severity === sev).length;
  return {
    schemaVersion: 1, ok: strict ? (errors === 0 && warnings === 0) : errors === 0,
    severity, scope, target: baseDir, tool: explicitTool, strict,
    summary: { severity, totalChecks: checks.length, ok: countBy("ok"), warn: countBy("warn"), error: countBy("error"), warnings, errors, totalIssues: issues.length },
    checks, issues,
  };
}

export function formatDoctorReport(report) {
  const s = report.summary;
  const status = report.ok ? (report.severity === "warn" ? "OK (with warnings)" : "OK") : (report.strict && s.errors === 0 ? "FAIL (strict)" : "FAIL");
  const lines = [
    `CANNBot Doctor — ${status} (scope=${report.scope}, tool=${report.tool ?? "all"})`,
    `  target: ${report.target}`,
    `  summary: checks=${s.totalChecks} (ok=${s.ok} warn=${s.warn} error=${s.error}) issues=${s.totalIssues} (warnings=${s.warnings} errors=${s.errors})`,
    "", "Checks:",
    ...report.checks.map((c) => `  [${c.severity.toUpperCase().padEnd(5)}] ${c.id}: ${c.title} (${c.issueCount} issue${c.issueCount === 1 ? "" : "s"})`),
  ];
  if (report.issues.length > 0) {
    lines.push("", "Issues:");
    for (const i of report.issues) {
      lines.push(`  ${i.severity.toUpperCase().padEnd(5)} [${i.code}]${i.path ? ` (${i.path})` : ""}: ${i.message}`);
      if (i.hint) lines.push(`        hint: ${i.hint}`);
    }
  }
  return lines.join("\n");
}
