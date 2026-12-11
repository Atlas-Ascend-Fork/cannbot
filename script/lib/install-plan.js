// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// SPDX-License-Identifier: MIT
// See script/LICENSE for the full license text.

import {
  accessSync, constants, existsSync, lstatSync, readdirSync,
  readFileSync, readlinkSync, realpathSync, statSync,
} from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from "node:path";
import { findPluginDirectory, pluginSourceDefinition } from "./plugin-bundle.js";
import { gitCommit, gitOutput, isInside, SHARED_SKILLS_PATH, usesSharedSkills } from "./skills-source.js";
import { hasWorkspace, planWorkspaceInstall } from "./workspace-install.js";

const NAME_RE = /^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*$/;
const DEFAULT_ASSETS = [
  "workflows", "scripts", "agents", "hooks", "config.json",
  "framework", "quickstart.md", "state_updates.md", "LICENSE", "SKILLS_LICENSE",
];

const safeLstat = (p) => { try { return lstatSync(p); } catch (e) { if (e.code === "ENOENT" || e.code === "ENOTDIR") return null; throw e; } };
const safeStat = (p) => { try { return statSync(p); } catch { return null; } };
const isWithin = (root, cand) => { const r = relative(root, cand); return r === "" || (r !== ".." && !r.startsWith(`..${sep}`) && !isAbsolute(r)); };
const relTo = (target, cand) => relative(target, cand) || ".";
const isPlainObject = (v) => Boolean(v) && typeof v === "object" && !Array.isArray(v);

function readJsonObject(filePath) {
  let raw;
  try { raw = readFileSync(filePath, "utf8"); } catch (e) {
    return { ok: false, reason: `unreadable file: ${e.code || e.message}` };
  }
  let parsed;
  try { parsed = JSON.parse(raw); } catch (e) {
    return { ok: false, reason: `invalid JSON: ${e.message}` };
  }
  if (!isPlainObject(parsed)) return { ok: false, reason: "JSON root must be an object" };
  return { ok: true, value: parsed };
}

function replacePluginRoot(value, replacement) {
  if (typeof value === "string") return value.replaceAll("${CLAUDE_PLUGIN_ROOT}", replacement);
  if (Array.isArray(value)) return value.map((entry) => replacePluginRoot(entry, replacement));
  if (!isPlainObject(value)) return value;
  return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, replacePluginRoot(v, replacement)]));
}

function validateInitializer(pluginDir, definition, skipInitializer) {
  if (definition.initializer === undefined || skipInitializer) return { initializer: null, diagnostic: null };
  const entry = definition.initializer;
  const label = typeof entry === "string" ? entry : String(entry);
  const resolved = typeof entry === "string" && entry && !isAbsolute(entry) ? resolve(pluginDir, entry) : null;
  let valid = Boolean(resolved && isWithin(pluginDir, resolved) && safeStat(resolved)?.isFile());
  if (valid) {
    try { valid = isWithin(realpathSync(pluginDir), realpathSync(resolved)); } catch { valid = false; }
  }
  const initializer = { entry: label, path: valid ? resolved : null, valid, executed: false };
  if (!valid) {
    return {
      initializer,
      diagnostic: { severity: "error", code: "INVALID_INITIALIZER", message: `initializer must be a file inside the plugin: ${label}`, path: label },
    };
  }
  return {
    initializer,
    diagnostic: {
      severity: "warning",
      code: "CUSTOM_INITIALIZER_SKIPPED",
      message: `plugin declares custom initializer '${label}'; it runs during real install and is skipped in --dry-run`,
      path: label,
    },
  };
}

function previewClaudeHookMerge(existing, rawDefinition, destinationRoot) {
  if (existing.hooks !== undefined && !isPlainObject(existing.hooks)) {
    return { ok: false, code: "INVALID_HOOK_SETTINGS", reason: "hook settings 'hooks' field must be an object" };
  }
  const definition = replacePluginRoot(rawDefinition, destinationRoot);
  if (definition.hooks !== undefined && !isPlainObject(definition.hooks)) {
    return { ok: false, code: "INVALID_HOOK_DEFINITION", reason: "hook definition 'hooks' field must be an object" };
  }
  const before = existing.hooks;
  const next = isPlainObject(before) ? { ...before } : {};
  for (const [event, entries] of Object.entries(definition.hooks ?? {})) {
    if (!Array.isArray(entries)) {
      return { ok: false, code: "INVALID_HOOK_DEFINITION", reason: `hook definition event '${event}' must be an array` };
    }
    const existingEntries = next[event];
    if (existingEntries !== undefined && !Array.isArray(existingEntries)) {
      return { ok: false, code: "INVALID_HOOK_SETTINGS", reason: `hook settings event '${event}' must be an array` };
    }
    const current = (existingEntries ?? []).flatMap((group) => {
      if (!isPlainObject(group)) return [group];
      const hooks = (Array.isArray(group.hooks) ? group.hooks : []).filter((hook) =>
        !hook?.command?.includes(`${destinationRoot}/hooks/`));
      return hooks.length ? [{ ...group, hooks }] : [];
    });
    const known = new Set(current.map((entry) => JSON.stringify(entry)));
    for (const entry of entries) {
      const serialized = JSON.stringify(entry);
      if (!known.has(serialized)) current.push(entry);
      known.add(serialized);
    }
    next[event] = current;
  }
  return { ok: true, changed: JSON.stringify(next) !== JSON.stringify(before) };
}

function previewNativeHookMerge(existing, matcher) {
  if (existing.hooks !== undefined && !isPlainObject(existing.hooks)) {
    return { ok: false, reason: "hook settings 'hooks' field must be an object" };
  }
  const groups = Array.isArray(existing.hooks?.PreToolUse) ? existing.hooks.PreToolUse : [];
  for (const group of groups) {
    const current = group?.matcher ?? "";
    for (const hook of Array.isArray(group?.hooks) ? group.hooks : []) {
      const args = Array.isArray(hook?.args) ? hook.args.join(" ") : "";
      const blob = `${hook?.command ?? ""} ${args}`;
      if (blob.includes("permission-guard.js")) {
        if (current === "" || current === "*") return { ok: true, changed: false };
        const present = current.split("|");
        const missing = matcher.split("|").filter((tool) => !present.includes(tool));
        return { ok: true, changed: missing.length > 0 };
      }
    }
  }
  return { ok: true, changed: true };
}

function recordHookSettingsConflict(ctx, key, rel, code, message, sourcePath) {
  const { operations, addError, addConflict, plannedHookSettings } = ctx;
  const prevIdx = plannedHookSettings.get(key);
  plannedHookSettings.set(key, "conflict");
  if (typeof prevIdx === "number") {
    operations[prevIdx] = { kind: "hook", action: "conflict", path: rel, source: sourcePath, reason: message };
    addError(code, message, rel);
  } else {
    addConflict("hook", rel, code, message, { source: sourcePath });
  }
}

function preflightHookSettingsTarget(ctx, settingsPath, sourcePath, previewFn) {
  const { target, operations, plannedHookSettings } = ctx;
  const key = resolve(settingsPath);
  const rel = relTo(target, settingsPath);
  if (plannedHookSettings.get(key) === "conflict") return;
  const ancErr = findAncestorConflict(target, settingsPath);
  if (ancErr) {
    recordHookSettingsConflict(ctx, key, rel, "PATH_ANCESTOR_CONFLICT", ancErr, sourcePath);
    return;
  }
  const stat = safeLstat(settingsPath);
  if (stat?.isSymbolicLink() || (stat && !stat.isFile())) {
    recordHookSettingsConflict(ctx, key, rel, "HOOK_SETTINGS_PATH_CONFLICT", `hook settings path is not a regular file: ${rel}`, sourcePath);
    return;
  }
  let existing = {};
  if (stat) {
    const loaded = readJsonObject(settingsPath);
    if (!loaded.ok) {
      recordHookSettingsConflict(ctx, key, rel, "INVALID_HOOK_SETTINGS", `invalid hook settings in ${rel} (${loaded.reason})`, sourcePath);
      return;
    }
    existing = loaded.value;
  }
  const merge = previewFn(existing);
  if (!merge.ok) {
    recordHookSettingsConflict(ctx, key, rel, merge.code ?? "INVALID_HOOK_SETTINGS", `${merge.reason}: ${rel}`, sourcePath);
    return;
  }
  const action = !stat ? "create" : merge.changed ? "update" : "skip";
  const reason = action === "create" ? "register hooks" : action === "update" ? "merge hook registrations" : "hooks already registered";
  const prevIdx = plannedHookSettings.get(key);
  if (typeof prevIdx === "number") {
    if (operations[prevIdx].action === "skip" && action === "update") {
      operations[prevIdx] = { ...operations[prevIdx], action: "update", reason };
    }
    return;
  }
  plannedHookSettings.set(key, operations.length);
  operations.push({ kind: "hook", action, path: rel, source: sourcePath, reason });
}

function planClaudeHookConfig(ctx, hooksDir, destinationRoot) {
  const { tool, configDir, target } = ctx;
  if (!["claude", "codex"].includes(tool)) return;
  const defPath = join(hooksDir, tool === "codex" ? "codex-hooks.json" : "hooks.json");
  if (!existsSync(defPath)) return;
  const settingsPath = join(configDir, tool === "codex" ? "hooks.json" : "settings.json");
  const loadedDef = readJsonObject(defPath);
  if (!loadedDef.ok) {
    recordHookSettingsConflict(ctx, resolve(settingsPath), relTo(target, settingsPath), "INVALID_HOOK_DEFINITION", `invalid hook definition ${defPath} (${loadedDef.reason})`, defPath);
    return;
  }
  preflightHookSettingsTarget(ctx, settingsPath, defPath, (existing) => previewClaudeHookMerge(existing, loadedDef.value, destinationRoot));
}

function planNativeHooks(ctx, pluginDir) {
  const { tool, configDir, planFile } = ctx;
  const nativeSpec = {
    claude: { src: join(pluginDir, "hooks", "claude", "permission-guard.js"), dest: join(configDir, "hooks", "permission-guard.js"), settings: join(configDir, "settings.json"), matcher: "Write|Edit|MultiEdit|NotebookEdit|Question" },
    trae: { src: join(pluginDir, "hooks", "trae", "permission-guard.js"), dest: join(configDir, "hooks", "permission-guard.js"), settings: join(configDir, "hooks.json"), matcher: "AskUserQuestion" },
    opencode: { src: join(pluginDir, "hooks", "opencode", "permission-guard.js"), dest: join(configDir, "plugin", "permission-guard.js"), settings: null, matcher: null },
  }[tool];
  if (!nativeSpec || !existsSync(nativeSpec.src)) return;
  planFile("hook", nativeSpec.dest, "HOOK_PATH_CONFLICT", "hook script path", { source: nativeSpec.src });
  if (nativeSpec.settings) {
    preflightHookSettingsTarget(ctx, nativeSpec.settings, nativeSpec.src, (existing) => previewNativeHookMerge(existing, nativeSpec.matcher));
  }
}

function planWorkflowRuntime(ctx, pluginDir) {
  const { target, operations, addConflict, addWarn, planFile } = ctx;
  const permTemplate = join(pluginDir, "skills", "workflow-agent-permissions", "hooks");
  if (existsSync(permTemplate)) {
    const permDest = join(target, ".cannbot", "permissions");
    const rel = relTo(target, permDest);
    const ancErr = findAncestorConflict(target, permDest);
    const stat = safeLstat(permDest);
    if (ancErr) addConflict("permissions", rel, "PATH_ANCESTOR_CONFLICT", ancErr);
    else if (stat?.isSymbolicLink() || (stat && !stat.isDirectory())) addConflict("permissions", rel, "PERMISSIONS_PATH_CONFLICT", `permissions path is not a directory: ${rel}`);
    else if (stat && readdirSync(permDest).length > 0) operations.push({ kind: "permissions", action: "skip", path: rel, reason: "existing workspace permissions kept" });
    else operations.push({ kind: "permissions", action: stat ? "update" : "create", path: rel });
  }
  const skillsRoot = join(pluginDir, "skills");
  const hasPluginSkills = existsSync(skillsRoot) && readdirSync(skillsRoot, { withFileTypes: true })
    .some((e) => e.isDirectory() && e.name.startsWith("plugin-") && existsSync(join(skillsRoot, e.name, "SKILL.md")));
  if (hasPluginSkills) {
    const settingsPath = join(target, ".cannbot", "settings.json");
    const { stat, conflicted } = planFile("settings", settingsPath, "SETTINGS_PATH_CONFLICT", "runtime settings path");
    if (!conflicted && stat?.isFile()) {
      const loaded = readJsonObject(settingsPath);
      if (!loaded.ok) {
        const rel = relTo(target, settingsPath);
        addWarn("INVALID_RUNTIME_SETTINGS", `runtime settings JSON in ${rel} is invalid and will be rebuilt (${loaded.reason})`, rel);
      }
    }
  }
}

function planDependencyHooks(ctx, dep, depDest, assetRoot) {
  if (!isPlainObject(dep.assets) || typeof dep.assets.plugin !== "string" || !dep.assets.plugin || isAbsolute(dep.assets.plugin)) return;
  const pluginRoot = resolve(depDest, dep.assets.plugin);
  if (!isInside(depDest, pluginRoot)) return;
  let manifest = {};
  const manifestPath = join(pluginRoot, "plugin-assets.json");
  if (existsSync(manifestPath)) {
    const loaded = readJsonObject(manifestPath);
    if (loaded.ok) manifest = loaded.value;
  }
  const hooksSpec = dep.assets.hooks ?? manifest.hooks;
  if (!isPlainObject(hooksSpec) || typeof hooksSpec.dir !== "string" || !hooksSpec.dir || isAbsolute(hooksSpec.dir)) return;
  const hooksSource = resolve(depDest, hooksSpec.dir);
  if (isInside(depDest, hooksSource) && existsSync(hooksSource)) {
    planClaudeHookConfig(ctx, hooksSource, assetRoot);
  }
}

function canonicalPath(path) {
  let cur = resolve(path);
  const missing = [];
  while (!safeLstat(cur) && dirname(cur) !== cur) { missing.unshift(basename(cur)); cur = dirname(cur); }
  const st = safeLstat(cur);
  if (st?.isSymbolicLink() && !existsSync(cur)) return resolve(canonicalPath(dirname(cur)), basename(cur), ...missing);
  return resolve(realpathSync(cur), ...missing);
}

function findAncestorConflict(target, dest) {
  let cur = dirname(dest);
  while (cur !== target && isWithin(target, cur)) {
    const st = safeLstat(cur);
    if (st?.isSymbolicLink()) return `ancestor path is a symlink: ${relTo(target, cur)}`;
    if (st && !st.isDirectory()) return `ancestor path is not a directory: ${relTo(target, cur)}`;
    if (dirname(cur) === cur) break;
    cur = dirname(cur);
  }
  return null;
}

function dirsEqual(srcDir, dstDir) {
  const list = (d) => readdirSync(d, { withFileTypes: true })
    .filter((e) => e.name !== "__pycache__" && !e.name.endsWith(".pyc"))
    .sort((a, b) => a.name.localeCompare(b.name));
  const [a, b] = [list(srcDir), list(dstDir)];
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    if (a[i].name !== b[i].name) return false;
    const [sp, dp] = [join(srcDir, a[i].name), join(dstDir, b[i].name)];
    const [ss, ds] = [safeStat(sp), safeLstat(dp)];
    if (!ss || !ds || ds.isSymbolicLink() || ss.isDirectory() !== ds.isDirectory()) return false;
    if (ss.isDirectory() ? !dirsEqual(sp, dp) : !readFileSync(sp).equals(readFileSync(dp))) return false;
  }
  return true;
}

function resolvePluginDirReadOnly(repoPath, pluginId) {
  for (const parent of ["plugins-official", "plugins-community", join("dist", "plugins")]) {
    const cand = findPluginDirectory(repoPath, parent, pluginId);
    if (!cand || !existsSync(join(cand, ".claude-plugin", "plugin.json"))) continue;
    if (existsSync(join(cand, "skills")) || hasWorkspace(cand)) return cand;
    const defPath = join(cand, "plugin-install.json");
    if (existsSync(defPath)) {
      try { if (JSON.parse(readFileSync(defPath, "utf8"))?.dependencies?.some((d) => d?.assets && typeof d.assets === "object")) return cand; } catch {}
    }
  }
  return null;
}

export function checkTargetDirectory(target) {
  const resolved = resolve(target);
  const diagnostics = [];
  const operations = [];
  const fail = (code, message, reason) => {
    diagnostics.push({ severity: "error", code, message, path: "." });
    operations.push({ kind: "directory", action: "conflict", path: ".", reason });
    return { exists: Boolean(safeStat(resolved)), writable: false, operations, diagnostics };
  };
  const lstat = safeLstat(resolved);
  if (lstat) {
    const stat = safeStat(resolved);
    if (lstat.isSymbolicLink() && !stat) return fail("TARGET_BROKEN_SYMLINK", `broken symlink: ${resolved}`, "broken symlink");
    if (!stat?.isDirectory()) return fail("TARGET_NOT_DIRECTORY", `not a directory: ${resolved}`, "not a directory");
    try { accessSync(resolved, constants.W_OK | constants.X_OK); } catch { return fail("TARGET_NOT_WRITABLE", `not writable: ${resolved}`, "not writable"); }
    return { exists: true, writable: true, operations, diagnostics };
  }
  let ancestor = dirname(resolved);
  while (!safeLstat(ancestor) && dirname(ancestor) !== ancestor) ancestor = dirname(ancestor);
  if (!safeStat(ancestor)?.isDirectory()) return fail("TARGET_PARENT_NOT_DIRECTORY", `parent is not a directory: ${ancestor}`, "parent is not a directory");
  try { accessSync(ancestor, constants.W_OK | constants.X_OK); } catch { return fail("TARGET_NOT_WRITABLE", `parent not writable: ${ancestor}`, "parent not writable"); }
  operations.push({ kind: "directory", action: "create", path: ".", reason: "target directory will be created" });
  return { exists: false, writable: true, operations, diagnostics };
}

function resolveSharedSkillsReadOnly(sourceRepo, sourceDef, skillsOption, addError) {
  if (!sourceRepo || !sourceDef) return null;
  if (!usesSharedSkills(sourceRepo, sourceDef)) {
    if (skillsOption !== undefined) addError("UNSUPPORTED_SKILLS_OPTION", "--skills requires a source plugin with cannbot-skills dependencies");
    return null;
  }
  const shared = resolve(sourceRepo, SHARED_SKILLS_PATH);
  if (skillsOption && existsSync(resolve(skillsOption))) {
    const local = resolve(skillsOption);
    const top = gitOutput(local, ["rev-parse", "--show-toplevel"]);
    if (!top || realpathSync.native(top) !== realpathSync.native(local) || !gitCommit(local)) {
      addError("INVALID_SKILLS_OPTION", `--skills path must be a Git repo root with a commit: ${local}`);
      return null;
    }
    return realpathSync(local);
  }
  if (skillsOption !== undefined && !/^(?:[0-9a-f]{7,40}|[0-9a-f]{64})$/i.test(skillsOption)) {
    addError("INVALID_SKILLS_OPTION", "--skills must be an existing local repo path or a Git SHA");
    return null;
  }
  if (!existsSync(join(shared, ".git"))) { addError("MISSING_SHARED_SKILLS", `${SHARED_SKILLS_PATH} is not initialized`); return null; }
  if (skillsOption === undefined && gitOutput(shared, ["status", "--porcelain"]) !== "") addError("DIRTY_SHARED_SKILLS", `${SHARED_SKILLS_PATH} has uncommitted changes`);
  return shared;
}

export function planInstall(input) {
  const {
    pluginId, tool, target: rawTarget, sourceRoot = null, pluginDir: explicitPluginDir = null,
    bundledRepository = null, skillsOption = undefined, registerNative = true,
    toolDirectories, initializing = [], seenSkillTargets = new Map(), skipInitializer = false,
  } = input;

  const target = resolve(rawTarget);
  const operations = [];
  const diagnostics = [];
  const dependencies = [];
  const prerequisites = [];
  let initializer = null;
  const addDiag = (severity, code, message, path = null) => diagnostics.push({ severity, code, message, ...(path ? { path } : {}) });
  const addError = (code, msg, path = null) => addDiag("error", code, msg, path);
  const addWarn = (code, msg, path = null) => addDiag("warning", code, msg, path);
  const addConflict = (kind, path, code, msg, extra = {}) => {
    operations.push({ kind, action: "conflict", path, ...extra, reason: msg });
    addError(code, msg, path);
  };
  const planFile = (kind, dest, code, label, extra = {}) => {
    const rel = relTo(target, dest);
    const ancErr = findAncestorConflict(target, dest);
    const stat = safeLstat(dest);
    if (ancErr) { addConflict(kind, rel, "PATH_ANCESTOR_CONFLICT", ancErr, extra); return { stat, conflicted: true }; }
    if (stat?.isSymbolicLink() || (stat && !stat.isFile())) {
      addConflict(kind, rel, code, `${label} is not a regular file: ${rel}`, extra);
      return { stat, conflicted: true };
    }
    operations.push({ kind, action: stat ? "update" : "create", path: rel, ...extra });
    return { stat, conflicted: false };
  };
  const pluginInfo = { id: pluginId, version: null, mode: "standard", sourceKind: sourceRoot ? "repository" : "package", pluginDir: null, skillInstallMode: "copy" };
  const finish = () => {
    const summary = { create: 0, update: 0, skip: 0, conflict: 0, errors: 0, warnings: 0 };
    for (const op of operations) if (summary[op.action] !== undefined) summary[op.action] += 1;
    for (const d of diagnostics) summary[d.severity === "error" ? "errors" : "warnings"] += 1;
    return { schemaVersion: 1, dryRun: true, ok: summary.errors === 0 && summary.conflict === 0, plugin: pluginInfo, initializer, tool, target, summary, operations, dependencies, prerequisites, diagnostics };
  };

  if (!toolDirectories?.[tool]) { addError("UNSUPPORTED_TOOL", `unsupported tool: ${tool}`); return finish(); }
  const tCheck = checkTargetDirectory(target);
  operations.push(...tCheck.operations);
  diagnostics.push(...tCheck.diagnostics);

  const sourceRepo = sourceRoot ? resolve(sourceRoot) : null;
  const selectedDir = explicitPluginDir ? resolve(sourceRepo ?? bundledRepository ?? process.cwd(), explicitPluginDir) : null;
  let sourceDef = null;
  if (sourceRepo) {
    try { sourceDef = pluginSourceDefinition(sourceRepo, pluginId, selectedDir); } catch (e) { addError("INVALID_PLUGIN_SOURCES", e.message); return finish(); }
  }
  const pluginDir = sourceDef?.pluginRoot ?? selectedDir
    ?? (sourceRepo ? resolvePluginDirReadOnly(sourceRepo, pluginId) : bundledRepository ? resolvePluginDirReadOnly(bundledRepository, pluginId) : null);
  pluginInfo.pluginDir = pluginDir;
  if (!pluginDir || !existsSync(pluginDir)) { addError("MISSING_PLUGIN_DIR", `plugin not found: '${pluginId}'`); return finish(); }
  const manifestPath = join(pluginDir, ".claude-plugin", "plugin.json");
  if (!existsSync(manifestPath)) { addError("MISSING_PLUGIN_MANIFEST", `missing manifest: ${manifestPath}`); return finish(); }
  let plugin;
  try { plugin = JSON.parse(readFileSync(manifestPath, "utf8")); } catch (e) { addError("INVALID_PLUGIN_MANIFEST", e.message); return finish(); }
  pluginInfo.version = plugin?.version ?? null;
  if (typeof plugin?.name !== "string" || !NAME_RE.test(plugin.name)) { addError("INVALID_PLUGIN_MANIFEST", `invalid name: ${plugin?.name}`); return finish(); }
  if (plugin.name !== pluginId) { addError("PLUGIN_NAME_MISMATCH", `requested ${pluginId}, manifest has ${plugin.name}`); return finish(); }

  let definition = {};
  const installDefPath = join(pluginDir, "plugin-install.json");
  if (existsSync(installDefPath)) {
    try { definition = JSON.parse(readFileSync(installDefPath, "utf8")); } catch (e) { addError("INVALID_INSTALL_DEFINITION", e.message); return finish(); }
  }
  if (initializing.includes(pluginId)) { addError("INITIALIZE_BEFORE_CYCLE", `cycle: ${[...initializing, pluginId].join(" -> ")}`); return finish(); }
  const initCheck = validateInitializer(pluginDir, definition, skipInitializer);
  initializer = initCheck.initializer;
  if (initCheck.diagnostic) diagnostics.push(initCheck.diagnostic);

  const layout = toolDirectories[tool];
  const configDir = layout.configDirs.map((n) => join(target, n)).find((p) => existsSync(p)) ?? join(target, layout.defaultConfigDir);
  const skillsDir = layout.skillsDir ? join(target, ...layout.skillsDir) : join(configDir, "skills");
  const registryPath = join(configDir, "cannbot-plugin.json");
  const checkRegistry = () => {
    const { stat, conflicted } = planFile("registry", registryPath, "REGISTRY_PATH_CONFLICT", "registry path");
    if (!conflicted && stat?.isFile()) {
      try { JSON.parse(readFileSync(registryPath, "utf8")); } catch (e) {
        const rel = relTo(target, registryPath);
        operations[operations.length - 1] = { kind: "registry", action: "conflict", path: rel, reason: e.message };
        addError("INVALID_REGISTRY_JSON", `invalid JSON in ${rel}`, rel);
      }
    }
  };

  if (hasWorkspace(pluginDir)) {
    pluginInfo.mode = "workspace";
    const ws = planWorkspaceInstall(pluginDir, target, tool);
    operations.push(...ws.operations);
    diagnostics.push(...ws.diagnostics);
    if (existsSync(join(pluginDir, "AGENTS.md"))) {
      for (const f of tool === "claude" ? ["AGENTS.md", "CLAUDE.md"] : ["AGENTS.md"]) planFile("instructions", join(target, f), "INSTRUCTIONS_PATH_CONFLICT", "instructions path");
    }
    checkRegistry();
    return finish();
  }

  const assetRoot = resolve(target, ".cannbot", "plugins", plugin.name);
  if (isWithin(assetRoot, resolve(pluginDir)) || (existsSync(assetRoot) && isWithin(realpathSync(assetRoot), realpathSync(pluginDir)))) {
    addError("PLUGIN_ASSET_OVERLAP", `plugin source overlaps assets destination: ${pluginDir}`, relTo(target, assetRoot));
  }
  const sharedRoot = resolveSharedSkillsReadOnly(sourceRepo, sourceDef, skillsOption, addError);
  const skillMode = sourceDef?.skillInstallMode ?? "copy";
  pluginInfo.skillInstallMode = skillMode;

  if (definition.initializeBefore !== undefined) {
    if (!Array.isArray(definition.initializeBefore)) addError("INVALID_INITIALIZE_BEFORE", "initializeBefore must be an array");
    else for (const prereq of definition.initializeBefore) {
      if (typeof prereq !== "string" || !NAME_RE.test(prereq)) { addError("INVALID_INITIALIZE_BEFORE", `invalid prerequisite: ${prereq}`); continue; }
      if (process.env.CANNBOT_PREINITIALIZED_PLUGIN === prereq) continue;
      const sub = planInstall({ ...input, pluginId: prereq, pluginDir: null, skillsOption: sharedRoot ?? skillsOption, initializing: [...initializing, plugin.name], seenSkillTargets });
      prerequisites.push({ plugin: prereq, ok: sub.ok, summary: sub.summary });
      operations.push(...sub.operations);
      diagnostics.push(...sub.diagnostics);
    }
  }

  const resolvedSkills = [];
  const localSeen = new Map();
  const addSkill = (source, label) => {
    const skillMd = join(source, "SKILL.md");
    if (!existsSync(skillMd)) { addConflict("skill", relTo(target, join(skillsDir, basename(source))), "MISSING_SKILL_SOURCE", `missing SKILL.md: ${source}`, { source }); return; }
    const name = readFileSync(skillMd, "utf8").match(/^name:\s*([^\r\n]+)$/m)?.[1]?.trim();
    if (!name || !NAME_RE.test(name)) { addError("INVALID_SKILL_MANIFEST", `invalid frontmatter name: ${skillMd}`); return; }
    const rel = relTo(target, join(skillsDir, name));
    const key = process.platform === "win32" ? name.toLowerCase() : name;
    const prev = localSeen.get(key);
    if (prev) { if (realpathSync(prev) !== realpathSync(source)) addConflict("skill", rel, "DUPLICATE_SKILL_TARGET", `duplicate Skill target '${name}' (${label})`, { source }); return; }
    const gPrev = seenSkillTargets.get(key);
    if (gPrev && realpathSync(gPrev.source) !== realpathSync(source)) { addConflict("skill", rel, "DUPLICATE_SKILL_TARGET", `Skill '${name}' collides with '${gPrev.plugin}'`, { source }); return; }
    localSeen.set(key, source);
    seenSkillTargets.set(key, { plugin: plugin.name, source });
    resolvedSkills.push({ name, source });
  };
  const scanSkills = (dir, label) => {
    if (!existsSync(dir)) return;
    for (const e of readdirSync(dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
      if (e.isDirectory() && existsSync(join(dir, e.name, "SKILL.md"))) addSkill(join(dir, e.name), label);
    }
  };
  if (sourceDef) {
    const repoBase = resolve(sourceRepo, sourceDef.skillsRepository);
    const sharedBase = resolve(sourceRepo, SHARED_SKILLS_PATH);
    for (const relSkill of sourceDef.skills) {
      if (typeof relSkill !== "string" || !relSkill) { addError("INVALID_SKILL_MANIFEST", "invalid Skill path"); continue; }
      let src = resolve(repoBase, relSkill);
      if (!isInside(repoBase, src)) { addError("SKILL_PATH_ESCAPE", `Skill escapes root: ${relSkill}`); continue; }
      if (sharedRoot && isInside(sharedBase, src)) src = resolve(sharedRoot, relative(sharedBase, src));
      addSkill(src, sourceDef.definitionPath);
    }
    scanSkills(join(sourceDef.pluginRoot, "skills"), "self-contained skills");
  } else {
    for (const relSkill of plugin.skills ?? []) addSkill(resolve(pluginDir, relSkill), "plugin.json");
    scanSkills(join(pluginDir, "skills"), "skills/");
    scanSkills(pluginDir, "plugin root");
  }

  for (const skill of resolvedSkills) {
    const dest = join(skillsDir, skill.name);
    const rel = relTo(target, dest);
    const meta = { source: skill.source, mode: skillMode };
    const ancErr = findAncestorConflict(target, dest);
    if (ancErr) { addConflict("skill", rel, "PATH_ANCESTOR_CONFLICT", ancErr, meta); continue; }
    const stat = safeLstat(dest);
    if (!stat) { operations.push({ kind: "skill", action: "create", path: rel, ...meta }); continue; }
    if (skillMode === "symlink") {
      if (stat.isSymbolicLink()) {
        const linked = resolve(dirname(dest), readlinkSync(dest));
        const same = existsSync(linked) && realpathSync(linked) === realpathSync(skill.source);
        operations.push({ kind: "skill", action: same ? "skip" : "update", path: rel, ...meta, reason: same ? "symlink up to date" : "repoint symlink" });
      } else if (sourceDef?.takeoverCopiedSkills) {
        operations.push({ kind: "skill", action: "update", path: rel, ...meta, reason: "backup copied skill" });
        addWarn("SKILL_COPIED_TAKEOVER", `existing Skill will be backed up before linking: ${rel}`, rel);
      } else addConflict("skill", rel, "SKILL_PATH_CONFLICT", `destination exists and is not a symlink: ${rel}`, meta);
    } else if (stat.isSymbolicLink()) addConflict("skill", rel, "SKILL_SYMLINK_CONFLICT", `destination is a symlink: ${rel}`, meta);
    else if (!stat.isDirectory()) addConflict("skill", rel, "SKILL_PATH_CONFLICT", `destination is not a directory: ${rel}`, meta);
    else if (!existsSync(join(dest, "SKILL.md")) && readdirSync(dest).length > 0) addConflict("skill", rel, "SKILL_NONEMPTY_CONFLICT", `non-empty directory without SKILL.md: ${rel}`, meta);
    else if (existsSync(join(dest, "SKILL.md")) && dirsEqual(skill.source, dest)) operations.push({ kind: "skill", action: "skip", path: rel, ...meta, reason: "already up to date" });
    else operations.push({ kind: "skill", action: "update", path: rel, ...meta, reason: "replace existing skill" });
  }

  const agentsDir = join(configDir, "agents");
  const seenAgents = new Map();
  for (const relAgent of plugin.agents ?? []) {
    const src = resolve(pluginDir, relAgent);
    if (!existsSync(src)) { addConflict("agent", relTo(target, join(agentsDir, basename(src))), "MISSING_AGENT_SOURCE", `missing agent: ${src}`, { source: src }); continue; }
    const fm = readFileSync(src, "utf8").match(/^---\r?\n([\s\S]*?)\r?\n---/)?.[1] ?? "";
    const name = fm.match(/^name:\s*(.+)$/m)?.[1]?.trim();
    const desc = fm.match(/^description:\s*(.+)$/m)?.[1]?.trim();
    if (!name || !desc || !NAME_RE.test(name)) { addError("INVALID_AGENT_MANIFEST", `invalid agent frontmatter: ${src}`); continue; }
    const dest = join(agentsDir, `${name}${tool === "codex" ? ".toml" : ".md"}`);
    if (seenAgents.has(name)) { addConflict("agent", relTo(target, dest), "DUPLICATE_AGENT_TARGET", `duplicate agent target '${name}'`, { source: src }); continue; }
    seenAgents.set(name, src);
    planFile("agent", dest, "AGENT_PATH_CONFLICT", "agent destination", { source: src });
  }

  const extraAssets = definition.assets ?? [];
  let hasAssets = false;
  if (!Array.isArray(extraAssets) || extraAssets.some((n) => typeof n !== "string" || !/^[A-Za-z0-9_-][A-Za-z0-9_.-]*$/.test(n))) {
    addError("INVALID_INSTALL_DEFINITION", "assets must list top-level asset names");
  } else {
    const cDest = canonicalPath(assetRoot);
    for (const name of new Set([...DEFAULT_ASSETS, ...extraAssets])) {
      const src = name === "SKILLS_LICENSE" && sharedRoot ? join(sharedRoot, "LICENSE") : join(pluginDir, name);
      if (!existsSync(src)) { if (extraAssets.includes(name)) addConflict("asset", relTo(target, join(assetRoot, name)), "MISSING_PLUGIN_ASSET", `missing asset: ${src}`, { source: src }); continue; }
      hasAssets = true;
      const cSrc = realpathSync(src);
      if (isWithin(cDest, cSrc) || isWithin(cSrc, cDest)) addError("PLUGIN_ASSET_OVERLAP", `asset overlaps destination: ${src}`, relTo(target, assetRoot));
    }
    if (hasAssets) {
      const stat = safeLstat(assetRoot);
      if (stat?.isSymbolicLink() || (stat && !stat.isDirectory())) addConflict("asset", relTo(target, assetRoot), "ASSET_PATH_CONFLICT", "asset destination is not a directory");
      else operations.push({ kind: "asset", action: stat ? "update" : "create", path: relTo(target, assetRoot) });
    }
  }

  if (existsSync(join(pluginDir, "AGENTS.md"))) planFile("instructions", join(target, tool === "claude" ? "CLAUDE.md" : "AGENTS.md"), "INSTRUCTIONS_PATH_CONFLICT", "instructions path");
  const hookCtx = { tool, target, configDir, operations, addError, addConflict, addWarn, planFile, plannedHookSettings: new Map() };
  planWorkflowRuntime(hookCtx, pluginDir);
  planNativeHooks(hookCtx, pluginDir);
  if (hasAssets) planClaudeHookConfig(hookCtx, join(pluginDir, "hooks"), assetRoot);
  if (existsSync(join(pluginDir, "hooks")) && ["dsh", "codearts"].includes(tool)) addWarn("UNSUPPORTED_HOOKS", `${tool} does not support project-level hooks`);

  const seenExposes = new Set();
  for (const dep of Array.isArray(definition.dependencies) ? definition.dependencies : []) {
    if (!dep?.name || !dep?.repository || /[\\/]/.test(dep.name)) { addError("INVALID_DEPENDENCY", `invalid dependency in ${installDefPath}`); continue; }
    const depDest = join(target, ".cannbot", "dependencies", plugin.name, dep.name);
    const depRel = relTo(target, depDest);
    if (dep.expose !== undefined) {
      const expDest = typeof dep.expose === "string" ? resolve(target, dep.expose) : null;
      if (!expDest || isAbsolute(dep.expose) || !isWithin(target, expDest) || expDest === target) addError("INVALID_DEPENDENCY_EXPOSE", `invalid expose path: ${dep.expose}`, String(dep.expose));
      else {
        const expRel = relTo(target, expDest);
        if (seenExposes.has(expRel)) addConflict("dependency-expose", expRel, "DUPLICATE_DEPENDENCY_EXPOSE", `duplicate expose target: ${expRel}`);
        else {
          seenExposes.add(expRel);
          const st = safeLstat(expDest);
          if (st && !st.isSymbolicLink()) { addWarn("DEPENDENCY_EXPOSE_CONFLICT", `expose path exists: ${expRel}`, expRel); operations.push({ kind: "dependency-expose", action: "skip", path: expRel, reason: "existing non-symlink" }); }
          else operations.push({ kind: "dependency-expose", action: st ? "update" : "create", path: expRel });
        }
      }
    }
    const baseDep = { name: dep.name, repository: dep.repository, required: Boolean(dep.required), path: depRel, expose: dep.expose ?? null };
    if (process.env.CANNBOT_SKIP_DEPENDENCY_REPOS === "1") {
      dependencies.push({ ...baseDep, status: "skipped" });
      operations.push({ kind: "dependency", action: "skip", path: depRel, reason: "CANNBOT_SKIP_DEPENDENCY_REPOS=1" });
    } else if (existsSync(join(depDest, ".git"))) {
      let status = "present";
      for (const reqPath of dep.requiredPaths ?? []) {
        const full = resolve(depDest, reqPath);
        if (!isInside(depDest, full) || !existsSync(full) || !safeLstat(full)?.isFile() || safeLstat(full).size === 0) {
          addError("MISSING_REQUIRED_DEPENDENCY_PATH", `dependency ${dep.name} missing file: ${reqPath}`, depRel);
          status = "conflict";
        }
      }
      dependencies.push({ ...baseDep, status });
      operations.push({ kind: "dependency", action: status === "conflict" ? "conflict" : "update", path: depRel });
      planDependencyHooks(hookCtx, dep, depDest, assetRoot);
    } else if (safeLstat(depDest)) {
      addDiag(dep.required ? "error" : "warning", "DEPENDENCY_NOT_GIT_REPO", `not a Git checkout: ${depRel}`, depRel);
      dependencies.push({ ...baseDep, status: "conflict" });
      operations.push({ kind: "dependency", action: dep.required ? "conflict" : "skip", path: depRel, reason: "non-git directory" });
    } else {
      dependencies.push({ ...baseDep, status: "missing" });
      operations.push({ kind: "dependency", action: "create", path: depRel, reason: `clone ${dep.repository}` });
    }
  }

  if (tool === "codex" && registerNative) {
    const userHome = resolve(process.env.HOME || homedir());
    const mktPath = join(userHome, ".agents", "plugins", "marketplace.json");
    if (existsSync(mktPath)) {
      try {
        const mkt = JSON.parse(readFileSync(mktPath, "utf8"));
        if (!mkt || typeof mkt !== "object" || Array.isArray(mkt) || typeof mkt.name !== "string" || !mkt.name || !Array.isArray(mkt.plugins)) addError("INVALID_CODEX_MARKETPLACE", `invalid Codex marketplace: ${mktPath}`, mktPath);
      } catch (e) { addError("INVALID_CODEX_MARKETPLACE", `invalid Codex marketplace JSON: ${e.message}`, mktPath); }
    }
    const codexRoot = canonicalPath(join(userHome, "plugins", plugin.name));
    for (const { input: cand, recursive } of [{ input: target }, { input: pluginDir }, ...resolvedSkills.map((s) => ({ input: s.source, recursive: true }))]) {
      const cCand = canonicalPath(cand);
      if (isWithin(codexRoot, cCand) || (recursive && isWithin(cCand, codexRoot))) addError("CODEX_PLUGIN_OVERLAP", `Codex plugin overlaps input: ${cand}`, codexRoot);
    }
    operations.push({ kind: "native-plugin", action: existsSync(codexRoot) ? "update" : "create", path: codexRoot });
  }

  checkRegistry();
  return finish();
}

export function formatInstallPlan(plan) {
  const ver = plan.plugin.version ? `@${plan.plugin.version}` : "";
  const lines = [
    `[DRY RUN] Installation plan for ${plan.plugin.id}${ver} (${plan.tool}) — ${plan.ok ? "READY" : "BLOCKED"}`,
    `  target: ${plan.target}`,
    `  mode: ${plan.plugin.mode} (${plan.plugin.sourceKind}, skills=${plan.plugin.skillInstallMode})`,
  ];
  if (plan.initializer) {
    const note = plan.initializer.valid ? "custom initializer runs on real install; skipped in dry-run" : "invalid custom initializer";
    lines.push(`  initializer: ${plan.initializer.entry} (${note})`);
  }
  lines.push(`  summary: create=${plan.summary.create} update=${plan.summary.update} skip=${plan.summary.skip} conflict=${plan.summary.conflict} errors=${plan.summary.errors} warnings=${plan.summary.warnings}`);
  if (plan.prerequisites.length) lines.push("", "Prerequisites:", ...plan.prerequisites.map((p) => `  - ${p.plugin} (${p.ok ? "ready" : "blocked"})`));
  if (plan.operations.length) lines.push("", "Planned operations:", ...plan.operations.map((op) => `  ${op.action.toUpperCase().padEnd(8)} [${op.kind}] ${op.path}${op.reason ? ` (${op.reason})` : ""}`));
  if (plan.dependencies.length) lines.push("", "Dependencies:", ...plan.dependencies.map((d) => `  - ${d.name} [${d.required ? "required" : "optional"}] status=${d.status} -> ${d.path}`));
  if (plan.diagnostics.length) lines.push("", "Diagnostics:", ...plan.diagnostics.map((d) => `  ${d.severity.toUpperCase()} [${d.code}]${d.path ? ` (${d.path})` : ""}: ${d.message}`));
  lines.push("", "Dry run: no files were written or deleted.");
  return lines.join("\n");
}
