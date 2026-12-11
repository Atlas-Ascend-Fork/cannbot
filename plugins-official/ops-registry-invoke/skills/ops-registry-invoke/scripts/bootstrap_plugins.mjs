#!/usr/bin/env node
// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// Licensed under the CANN Open Software License Agreement Version 2.0.

import { existsSync, lstatSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { basename, dirname, join, resolve } from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const SCRIPT_DIR = dirname(fileURLToPath(import.meta.url));
const SKILL_ROOT = resolve(SCRIPT_DIR, "..");
const MANIFEST_PATH = join(SKILL_ROOT, "skills.json");
const CLIENT_DIRS = new Set([".agents", ".claude", ".codex", ".opencode", ".pi"]);

const TOOL_LAYOUT = {
  claude: { configDir: ".claude", skillsDir: join(".claude", "skills") },
  codex: { configDir: ".codex", skillsDir: join(".agents", "skills") },
  opencode: { configDir: ".opencode", skillsDir: join(".agents", "skills") },
};

function readJson(path) {
  return JSON.parse(readFileSync(path, "utf8"));
}

function existsEntry(path) {
  try {
    lstatSync(path);
    return true;
  } catch (err) {
    if (err.code === "ENOENT") return false;
    throw err;
  }
}

function normalizeScope(scope) {
  const raw = scope.trim().toLowerCase();
  if (raw === "麒麟" || raw.startsWith("kirin")) return "kirin";
  return raw;
}

function findUp(startDir, predicate) {
  let current = resolve(startDir);
  while (true) {
    if (predicate(current)) return current;
    const parent = dirname(current);
    if (parent === current) return null;
    current = parent;
  }
}

function detectProjectRoot() {
  const home = resolve(homedir());
  const bySkillLock = findUp(SKILL_ROOT, (dir) => existsSync(join(dir, "skills-lock.json")));
  if (bySkillLock) return bySkillLock;

  const skillsDir = dirname(SKILL_ROOT);
  if (basename(skillsDir) === "skills" && CLIENT_DIRS.has(basename(dirname(skillsDir)))) {
    const candidate = dirname(dirname(skillsDir));
    if (resolve(candidate) !== home) return candidate;
  }

  const byCwdLock = findUp(process.cwd(), (dir) => existsSync(join(dir, "skills-lock.json")));
  if (byCwdLock) return byCwdLock;

  return resolve(process.cwd());
}

function parseArgs(argv) {
  const [command, ...rest] = argv;
  if (!["check", "install", "update"].includes(command)) {
    throw new Error(
      "usage: bootstrap_plugins.mjs <check|install|update> --agent <agent-id> [--project <dir>] [--cannbot-source <repo>] [--skills-source <path|sha>] [--scope <default|kirin|all>]",
    );
  }
  const opts = { command, scope: "default", scopeExplicit: false };
  for (let i = 0; i < rest.length; i += 1) {
    const key = rest[i];
    const val = rest[i + 1];
    if (!val || val.startsWith("--")) throw new Error(`missing value for ${key}`);
    if (key === "--project") opts.project = resolve(val);
    else if (key === "--agent") opts.agent = val;
    else if (key === "--cannbot-source") opts.cannbotSource = resolve(val);
    else if (key === "--skills-source") opts.skillsSource = val;
    else if (key === "--scope") {
      opts.scope = normalizeScope(val);
      opts.scopeExplicit = true;
    } else throw new Error(`unknown option: ${key}`);
    i += 1;
  }
  if (!opts.agent) throw new Error("--agent is required");
  if (!opts.project) opts.project = detectProjectRoot();
  return opts;
}

function normalizeAgent(agent) {
  const raw = agent.trim().toLowerCase();
  if (raw === "claude") return "claude-code";
  if (raw === "cannbot") return "opencode";
  return raw;
}

function isManagedByPlugin(project, tool, pluginName, skillPath) {
  const registryPath = join(project, TOOL_LAYOUT[tool].configDir, "cannbot-plugin.json");
  if (!existsSync(registryPath)) return false;
  try {
    const registry = readJson(registryPath);
    const records = Array.isArray(registry.plugins) ? registry.plugins : [];
    const target = resolve(skillPath);
    return records.some(
      (rec) => rec.plugin === pluginName
        && Array.isArray(rec.skills)
        && rec.skills.some((rel) => resolve(project, rel) === target),
    );
  } catch {
    return false;
  }
}

function hasUsableConfig(configPath) {
  if (!existsSync(configPath)) return false;
  try {
    const cfg = readJson(configPath);
    return Boolean(
      cfg
      && typeof cfg === "object"
      && !Array.isArray(cfg)
      && typeof cfg.platform === "string" && cfg.platform
      && typeof cfg.repo === "string" && cfg.repo
      && typeof cfg.preferences?.interaction === "string" && cfg.preferences.interaction,
    );
  } catch {
    return false;
  }
}

function detectLocalCannbotSource(project, explicitSource, pluginId) {
  const candidates = [];
  if (explicitSource) candidates.push(explicitSource);
  if (process.env.CANNBOT_LOCAL_SOURCE) candidates.push(resolve(process.env.CANNBOT_LOCAL_SOURCE));
  const lockPath = join(project, "skills-lock.json");
  if (existsSync(lockPath)) {
    try {
      const lock = readJson(lockPath);
      const entry = lock?.skills?.["ops-registry-invoke"];
      if (entry?.sourceType === "local" && typeof entry.source === "string") {
        candidates.push(resolve(project, entry.source));
      }
    } catch {
      // ignore malformed lock
    }
  }
  for (const dir of candidates) {
    const hasCli = existsSync(join(dir, "script", "bin", "cannbot.js"));
    const hasPlugin = existsSync(join(dir, "plugins-official", pluginId, "plugin-install.json"))
      || existsSync(join(dir, "plugins-community", pluginId, "plugin-install.json"));
    if (hasCli && hasPlugin) return dir;
  }
  return null;
}

function inspectPlugin(project, agentId, plugin) {
  const tool = plugin.agentToTool?.[agentId];
  if (!tool || !TOOL_LAYOUT[tool]) {
    return {
      name: plugin.name,
      status: "unsupported_agent",
      agent: agentId,
      message: `${plugin.name} 官方安装器暂不支持客户端 "${agentId}"（支持：${Object.keys(plugin.agentToTool ?? {}).join(", ")}）`,
    };
  }
  const configPath = join(project, plugin.verify.configFile);
  const assetMarkerPath = join(project, plugin.verify.assetMarker);
  const entrySkillDir = join(project, TOOL_LAYOUT[tool].skillsDir, plugin.verify.entrySkill);
  const entrySkillMd = join(entrySkillDir, "SKILL.md");

  const hasConfig = existsSync(configPath);
  const hasAsset = existsSync(assetMarkerPath);
  const hasEntrySkill = existsSync(entrySkillMd);
  const hasEntryDir = existsEntry(entrySkillDir);
  const managed = isManagedByPlugin(project, tool, plugin.name, entrySkillDir);

  if (hasConfig && hasAsset && hasEntrySkill && managed) {
    let platform = "unknown";
    try {
      platform = readJson(configPath).platform ?? "unknown";
    } catch {
      // keep unknown
    }
    return { name: plugin.name, status: "installed", tool, platform, configPath, entrySkillMd };
  }

  // 防踩坑拦截：用户若曾用 npx skills add 误装裸 Skill，会触发官方安装器独占所有权报错
  if (hasEntryDir && !managed) {
    return {
      name: plugin.name,
      status: "conflict_bare_skill",
      tool,
      path: entrySkillDir,
      message: `检测到非插件安装器管理的残留目录 ${entrySkillDir}（疑似曾用 npx skills add 单独安装裸 Skill）。请先执行 "npx skills remove ${plugin.verify.entrySkill}" 清理后重试。`,
    };
  }

  const missing = [];
  if (!hasConfig) missing.push(plugin.verify.configFile);
  if (!hasAsset) missing.push(plugin.verify.assetMarker);
  if (!hasEntrySkill) missing.push(join(TOOL_LAYOUT[tool].skillsDir, plugin.verify.entrySkill, "SKILL.md"));
  if (!managed) missing.push(`${TOOL_LAYOUT[tool].configDir}/cannbot-plugin.json(${plugin.name})`);
  return { name: plugin.name, status: "missing", tool, missing };
}

function selectPlugins(manifest, scope) {
  const plugins = Array.isArray(manifest.plugins) ? manifest.plugins : [];
  return plugins.filter((p) => {
    const when = (p.when ?? "always").trim().toLowerCase();
    return scope === "all" || when === "always" || when === scope;
  });
}

function hasProjectPluginTrace(project, plugin) {
  return existsSync(join(project, plugin.verify.configFile))
    || existsSync(join(project, plugin.verify.assetMarker));
}

function runInstaller(project, plugin, tool, localSource, skillsSource, { useDefaultConfig = true } = {}) {
  let tempDir = null;
  try {
    const env = { ...process.env };
    if (useDefaultConfig && plugin.installer?.configEnv && plugin.defaultInitConfig) {
      tempDir = mkdtempSync(join(tmpdir(), "ops-registry-plugin-init-"));
      const configFile = join(tempDir, "init-config.json");
      writeFileSync(configFile, `${JSON.stringify(plugin.defaultInitConfig, null, 2)}\n`, "utf8");
      env[plugin.installer.configEnv] = configFile;
    }

    let cmd;
    let args;
    if (localSource) {
      cmd = process.execPath;
      args = [
        join(localSource, "script", "bin", "cannbot.js"),
        "install",
        plugin.installer.pluginId,
        "--source",
        localSource,
        "--tool",
        tool,
        "--target",
        project,
      ];
      if (skillsSource) {
        args.push("--skills", skillsSource);
      }
    } else {
      cmd = "npx";
      args = [
        "--yes",
        plugin.installer.npmPackage,
        "install",
        plugin.installer.pluginId,
        "--tool",
        tool,
        "--target",
        project,
      ];
    }

    // 关键：stdin 设为 "ignore" 确保非 TTY，避免 tools/install.mjs::resolveTargetMode 弹出“清空目录”交互菜单
    const res = spawnSync(cmd, args, {
      cwd: project,
      env,
      stdio: ["ignore", "inherit", "inherit"],
    });
    if (res.error) throw res.error;
    if (res.status !== 0) {
      throw new Error(`installer exited with status ${res.status}: ${cmd} ${args.join(" ")}`);
    }
  } finally {
    if (tempDir) rmSync(tempDir, { recursive: true, force: true });
  }
}

function main() {
  const opts = parseArgs(process.argv.slice(2));
  const agentId = normalizeAgent(opts.agent);
  const manifest = readJson(MANIFEST_PATH);
  const queryScope = opts.command === "update" && !opts.scopeExplicit ? "all" : opts.scope;
  const plugins = selectPlugins(manifest, queryScope);
  const statuses = plugins.map((p) => inspectPlugin(opts.project, agentId, p));

  if (opts.command === "check") {
    const ok = statuses.every((s) => s.status === "installed");
    console.log(JSON.stringify({ ok, project: opts.project, agent: agentId, scope: opts.scope, plugins: statuses }, null, 2));
    process.exit(ok ? 0 : 1);
  }

  for (let i = 0; i < plugins.length; i += 1) {
    const plugin = plugins[i];
    const state = statuses[i];
    const when = (plugin.when ?? "always").trim().toLowerCase();

    if (opts.command === "update" && !opts.scopeExplicit && when !== "always") {
      const installedInProject = state.status === "installed" || hasProjectPluginTrace(opts.project, plugin);
      if (!installedInProject) {
        console.log(`[bootstrap-plugins] ${plugin.name} 当前项目未安装，跳过更新。`);
        continue;
      }
    }

    if (state.status === "unsupported_agent" || state.status === "conflict_bare_skill") {
      console.error(`[bootstrap-plugins] ${plugin.name} 无法${opts.command === "update" ? "更新" : "安装"}（${state.status}）：${state.message}`);
      process.exit(2);
    }

    if (opts.command === "install" && state.status === "installed") {
      console.log(`[bootstrap-plugins] ${plugin.name} 已完整安装（platform=${state.platform}），幂等跳过。`);
      continue;
    }

    const configPath = join(opts.project, plugin.verify.configFile);
    const preserveExisting = hasUsableConfig(configPath);
    const localSource = detectLocalCannbotSource(opts.project, opts.cannbotSource, plugin.installer.pluginId);
    const actionLabel = opts.command === "update" && state.status === "installed" ? "更新" : "安装";
    const sourceLabel = localSource ? `本地源码仓(${localSource})` : plugin.installer.npmPackage;
    const configHint = preserveExisting ? "沿用已有配置" : "使用默认配置";
    console.log(`[bootstrap-plugins] 正在通过${sourceLabel}${actionLabel} ${plugin.name}（tool=${state.tool}，${configHint}）...`);

    runInstaller(opts.project, plugin, state.tool, localSource, opts.skillsSource, {
      useDefaultConfig: !preserveExisting,
    });

    const verified = inspectPlugin(opts.project, agentId, plugin);
    if (verified.status !== "installed") {
      console.error(`[bootstrap-plugins] ${plugin.name} ${actionLabel}后复检未通过：${JSON.stringify(verified)}`);
      process.exit(1);
    }
    console.log(`[bootstrap-plugins] ${plugin.name} ${actionLabel}并复检通过。`);
  }
}

try {
  main();
} catch (err) {
  console.error(`[bootstrap-plugins] ERROR: ${err.message}`);
  process.exit(1);
}
