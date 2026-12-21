#!/usr/bin/env node
// Copyright (c) 2026 CANNBot contributors
// SPDX-License-Identifier: MIT
// See script/LICENSE for the full license text.


import {
  chmodSync,
  cpSync,
  existsSync,
  lstatSync,
  mkdirSync,
  readdirSync,
  readFileSync,
  readlinkSync,
  realpathSync,
  renameSync,
  rmSync,
  rmdirSync,
  symlinkSync,
  unlinkSync,
  writeFileSync,
} from "node:fs";
import { createHash } from "node:crypto";
import { homedir } from "node:os";
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath, pathToFileURL } from "node:url";
import { findPluginDirectory, pluginSourceDefinition } from "../lib/plugin-bundle.js";
import { gitCommit, gitOutput, isInside, prepareSharedSkills, resolveSkillSource, sourceRevisions } from "../lib/skills-source.js";
import { installWorkspace, hasWorkspace, preflightWorkspaceFiles } from "../lib/workspace-install.js";
import { formatInstallPlan, planInstall } from "../lib/install-plan.js";
import { formatDoctorReport, runDoctor } from "../lib/doctor.js";

const installerPackage = readJson(new URL("../package.json", import.meta.url));
const OPENCODE_PLUGIN_SPEC = `${installerPackage.name}@${installerPackage.version}`;
const BUNDLED_REPOSITORY = fileURLToPath(new URL("../", import.meta.url));
const PACKAGE_CACHEBUSTER = `cannbot-${installerPackage.version.replaceAll(".", "-")}`;
const INSTALL_NAME_PATTERN = /^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*$/;
const TOOL_DIRECTORIES = Object.freeze({
  opencode: { configDirs: [".opencode"], defaultConfigDir: ".opencode", skillsDir: [".agents", "skills"] },
  codex: { configDirs: [".codex"], defaultConfigDir: ".codex", skillsDir: [".agents", "skills"] },
  claude: { configDirs: [".claude"], defaultConfigDir: ".claude" },
  trae: { configDirs: [".traecli", ".marscode", ".trae", ".trae-cn"], defaultConfigDir: ".trae" },
  dsh: { configDirs: [".dsh"], defaultConfigDir: ".dsh" },
  pi: { configDirs: [".pi"], defaultConfigDir: ".pi" },
  hermes: { configDirs: [".hermes"], defaultConfigDir: ".hermes" },
  codearts: { configDirs: [".codeartsdoer"], defaultConfigDir: ".codeartsdoer" },
});
const TOOL_NAMES = Object.keys(TOOL_DIRECTORIES);
const INSTALL_USAGE = `cannbot install <plugin> --tool <${TOOL_NAMES.join("|")}> [--target <dir>] [--source <repository>] [--plugin-dir <dir>] [--override-skills <dir>] [--skills <SHA|path>] [--dry-run] [--json]`;
const DOCTOR_USAGE = `cannbot doctor [--tool <${TOOL_NAMES.join("|")}>] [--scope <user|project>] [--project-dir <dir>] [--json] [--strict]`;
const LAUNCH_COMMANDS = Object.freeze({
  opencode: "opencode",
  codex: "codex",
  claude: "claude",
  trae: "trae",
  dsh: "dsh",
  pi: "pi",
  hermes: "hermes",
  codearts: "CodeArts CLI / IDE",
});
const USAGE_GUIDES = Object.freeze({
  "ops-perf-optimize": `选择使用方式（将 /path/to/... 和目标 SoC 替换为实际配置）：

方式一：自动化调优

  请对 /path/to/operator/ 执行自动化性能调优，目标 SoC 为 Ascend950。
  性能用例：/path/to/cases.csv；功能用例复用性能用例。
  性能对标：同环境原始实现，逐 case 目标比例 1.2x；固定优化 3 轮。
  Python：/path/to/venv/bin/python；CANN：source /path/to/Ascend/cann/bin/setenv.bash。
  中间结果输出到 /path/to/output/。

方式二：交互式调优

  Step 1：性能分析与方案生成

  对 /path/to/operator/，先只采集性能并分析瓶颈、输出方案，完成后暂停，等我选择再实施。
  使用 ops-profiling-report 采集，结合 ascendc-perf-optimize 和 ascendc-performance-best-practices 分析。
  目标 SoC：Ascend950；用例：/path/to/cases.csv；Python：/path/to/venv/bin/python。
  CANN：source /path/to/Ascend/cann/bin/setenv.bash；输出到 /path/to/output/。

  Step 1 完成后，可自主审视方案，并与 Agent 对话修改；确认方案后再进入 Step 2。

  Step 2：按照生成的方案进行优化

  请对 /path/to/operator/ 做性能优化，采用审阅修改后确认的 <方案编号>。
  沿用已确认的环境、用例、约束和输出目录，实施方案并验证精度与性能。
  输出候选的逐 case 性能对比和精度结果，完成后暂停，等我确认再做全量验收与回集成。

  Step 3：全量验收与原工程回集成

  使用上一步保留的可信实现，完成全量精度与性能验收，并回集成到 /path/to/operator/。
  验证原工程调用方式，输出最终逐 case 性能对比、代码位置、验证报告和复现命令。`,
});

function fail(message) {
  console.error(`cannbot: ${message}`);
  process.exit(1);
}

function validateInstallName(name, label) {
  if (typeof name !== "string" || !INSTALL_NAME_PATTERN.test(name)) {
    fail(`${label} must be a path-safe identifier: ${name}`);
  }
}

function run(command, args, cwd, stdio = "inherit") {
  const result = spawnSync(command, args, { cwd, stdio, encoding: "utf8" });
  if (result.error) fail(`${command} failed: ${result.error.message}`);
  if (result.status !== 0) fail(`${command} exited with status ${result.status}`);
  return result;
}

function tryRun(command, args, cwd) {
  const result = spawnSync(command, args, { cwd, stdio: "inherit" });
  return !result.error && result.status === 0;
}

function printHelp(topic) {
  if (topic === "doctor") {
    console.log(`usage: ${DOCTOR_USAGE}`);
  } else if (topic === "install") {
    console.log(`usage: ${INSTALL_USAGE}`);
  } else {
    console.log(`usage:\n  ${INSTALL_USAGE}\n  ${DOCTOR_USAGE}`);
  }
}

function parseDoctorArgs(rest) {
  const options = { command: "doctor", scope: "project", json: false, strict: false };
  for (let index = 0; index < rest.length; index += 1) {
    const key = rest[index];
    if (key === "-h" || key === "--help") return { command: "help", topic: "doctor" };
    if (key === "--json") { options.json = true; continue; }
    if (key === "--strict") { options.strict = true; continue; }
    const value = rest[index + 1];
    if (!value || value.startsWith("--")) fail(`missing value for ${key}`);
    if (key === "--tool") options.tool = value;
    else if (key === "--scope") options.scope = value;
    else if (key === "--project-dir") options.projectDir = resolve(value);
    else fail(`unknown option: ${key}`);
    index += 1;
  }
  if (!["user", "project"].includes(options.scope)) fail("--scope must be one of: user, project");
  if (options.tool !== undefined && !TOOL_DIRECTORIES[options.tool]) {
    fail(`--tool must be one of: ${TOOL_NAMES.join(", ")}`);
  }
  if (options.scope === "user" && options.projectDir !== undefined) {
    fail("--project-dir cannot be combined with --scope user");
  }
  return options;
}

function parseArgs(argv) {
  if (["-h", "--help", "help"].includes(argv[0])) {
    return { command: "help", topic: argv[1] ?? null };
  }
  if (argv[0] === "doctor") return parseDoctorArgs(argv.slice(1));
  if (argv[0] === "install" && ["-h", "--help"].includes(argv[1])) {
    return { command: "help", topic: "install" };
  }
  const [command, pluginId, ...rest] = argv;
  if (command !== "install" || !pluginId) {
    fail(`usage:\n  ${INSTALL_USAGE}\n  ${DOCTOR_USAGE}`);
  }
  validateInstallName(pluginId, "plugin id");
  const options = { command, pluginId, target: process.cwd(), dryRun: false, json: false };
  for (let index = 0; index < rest.length;) {
    const key = rest[index++];
    if (key === "--dry-run") {
      options.dryRun = true;
      continue;
    }
    if (key === "--json") {
      options.json = true;
      continue;
    }
    const value = rest[index++];
    if (key === "--plugin-enable") {
      const state = rest[index++];
      if (!value || value.startsWith("-") || !["on", "off"].includes(state)) {
        fail("--plugin-enable requires <name> <on|off>");
      }
      options.pluginEnable = value;
      options.pluginEnableState = state;
      continue;
    }
    if (!value || value.startsWith("-")) {
      if (key === "--target") fail("missing value for --target (use ./ for a directory name starting with -)");
      fail(`missing value for ${key}`);
    }
    if (key === "--tool") options.tool = value === "claudecode" ? "claude" : value;
    else if (key === "--target") options.target = resolve(value);
    else if (key === "--source" || key === "--repo") options.source = resolve(value);
    else if (key === "--plugin-dir") options.pluginDir = value;
    else if (key === "--mode") options.mode = value;
    else if (key === "--override-skills") options.overrideSkills = resolve(value);
    else if (key === "--skills") {
      if (options.skills !== undefined) fail("--skills requires one SHA or local repository path");
      options.skills = value;
    } else fail(`unknown option: ${key}`);
  }
  if (options.json && !options.dryRun) {
    fail("--json is only supported with --dry-run");
  }
  if (!TOOL_DIRECTORIES[options.tool]) {
    fail(`--tool must be one of: ${TOOL_NAMES.join(", ")}`);
  }
  return options;
}

function declaresDependencyAssets(pluginDir) {
  const definitionPath = join(pluginDir, "plugin-install.json");
  if (!existsSync(definitionPath)) return false;
  let definition;
  try {
    definition = readJson(definitionPath);
  } catch {
    return false;
  }
  const dependencies = Array.isArray(definition?.dependencies) ? definition.dependencies : [];
  // A plugin whose Skills arrive through a dependency repository's asset manifest
  // has no local skills/ directory; the assets declaration is what makes it whole.
  return dependencies.some((dependency) => dependency?.assets && typeof dependency.assets === "object");
}

function resolvePluginDir(repoPath, pluginId) {
  for (const parent of ["plugins-official", "plugins-community", join("dist", "plugins")]) {
    const candidate = findPluginDirectory(repoPath, parent, pluginId);
    if (candidate
        && existsSync(join(candidate, ".claude-plugin", "plugin.json"))
        && (existsSync(join(candidate, "skills")) || declaresDependencyAssets(candidate)
          || hasWorkspace(candidate))) return candidate;
  }
  return null;
}

function containsPlugin(repoPath, pluginId) {
  return resolvePluginDir(repoPath, pluginId) !== null;
}

function resolveBundle(override, pluginId, pluginDirectory = null) {
  if (override) {
    const source = pluginSourceDefinition(override, pluginId, pluginDirectory);
    if (source) return source.pluginRoot;
    if (pluginDirectory) return pluginDirectory;
    if (containsPlugin(override, pluginId)) return resolvePluginDir(override, pluginId);
    fail(`invalid CANNBot repository: ${override}`);
  }

  if (pluginDirectory) return pluginDirectory;
  if (containsPlugin(BUNDLED_REPOSITORY, pluginId)) return resolvePluginDir(BUNDLED_REPOSITORY, pluginId);

  fail(`plugin not included in this CANNBot release: ${pluginId}`);
}

function readJson(path) {
  return JSON.parse(readFileSync(path, "utf8"));
}

function writeJsonAtomic(path, value) {
  mkdirSync(dirname(path), { recursive: true });
  const temporary = `${path}.${process.pid}.tmp`;
  writeFileSync(temporary, `${JSON.stringify(value, null, 2)}\n`);
  renameSync(temporary, path);
}

function instructionMarkers(pluginName) {
  return {
    start: `<!-- cannbot:${pluginName}:start -->`,
    end: `<!-- cannbot:${pluginName}:end -->`,
  };
}

function installSkill(source, destination, mode, options = {}) {
  if (mode === "symlink") {
    if (pathExists(destination)) {
      if (!lstatSync(destination).isSymbolicLink()) {
        if (!options.takeoverCopied) {
          fail(`Skill destination already exists and is not a symlink: ${destination}`);
        }
        const backup = `${destination}.backup-${Date.now()}`;
        renameSync(destination, backup);
        console.warn(`cannbot: moved copied Skill aside before linking: ${destination} -> ${backup}`);
      } else {
        unlinkSync(destination);
      }
    }
    const linkTarget = process.platform === "win32"
      ? resolve(source)
      : relative(dirname(destination), source) || ".";
    symlinkSync(linkTarget, destination, process.platform === "win32" ? "junction" : "dir");
    return;
  }
  rmSync(destination, { recursive: true, force: true });
  cpSync(source, destination, { recursive: true, dereference: true });
}

function isWithin(root, candidate) {
  const path = relative(root, candidate);
  return path === "" || (path !== ".." && !path.startsWith(`..${sep}`) && !isAbsolute(path));
}

function installPluginAssets(pluginDir, plugin, target, sourceDefinition, skillRewrites, sharedSkills, extraAssets = []) {
  const relativeRoot = `.cannbot/plugins/${plugin.name}`;
  const destinationRoot = join(target, relativeRoot);
  // Model inference agents also run from the nested infer repository or model directory.
  const assets = {
    destinationRoot,
    relativeRoot,
    referenceRoot: plugin.name === "model-infer-optimize" ? destinationRoot : relativeRoot,
  };
  const missing = [];
  let existing = resolve(destinationRoot);
  while (!existsSync(existing)) {
    const parent = dirname(existing);
    if (parent === existing) fail(`cannot resolve asset destination: ${destinationRoot}`);
    missing.unshift(basename(existing));
    existing = parent;
  }
  const canonicalDestination = resolve(realpathSync(existing), ...missing);
  const sources = [];
  if (!Array.isArray(extraAssets) || extraAssets.some((name) =>
    typeof name !== "string" || !/^[A-Za-z0-9_-][A-Za-z0-9_.-]*$/.test(name))) {
    fail("plugin-install.json assets must list top-level asset names");
  }
  const assetNames = new Set(["workflows", "scripts", "agents", "hooks", "config.json", "framework",
    "quickstart.md", "state_updates.md", "LICENSE", "SKILLS_LICENSE", ...extraAssets]);
  for (const name of assetNames) {
    let source = join(pluginDir, name);
    if (name === "SKILLS_LICENSE" && sharedSkills) {
      source = join(sharedSkills.root, "LICENSE");
    } else if (!existsSync(source) && sourceDefinition && name === "LICENSE") {
      source = join(dirname(pluginDir), "LICENSE");
      if (!existsSync(source)) source = resolve(pluginDir, "../..", "LICENSE");
    } else if (!existsSync(source) && sourceDefinition && name === "SKILLS_LICENSE") {
      source = join(sharedSkills?.root ?? resolve(pluginDir, "..", "..", sourceDefinition.skillsRepository), "LICENSE");
    }
    if (!existsSync(source)) {
      if (extraAssets.includes(name)) fail(`declared plugin asset is missing: ${source}`);
      continue;
    }
    const canonicalSource = realpathSync(source);
    if (isWithin(canonicalDestination, canonicalSource) || isWithin(canonicalSource, canonicalDestination)) {
      fail(`plugin asset source overlaps its destination: ${source}`);
    }
    sources.push({ name, source });
  }
  rmSync(destinationRoot, { recursive: true, force: true });
  mkdirSync(destinationRoot, { recursive: true });
  const copyOptions = { recursive: true, dereference: true };
  if (extraAssets.length) {
    copyOptions.filter = (path) => !["__pycache__", ".pytest_cache"].includes(basename(path))
      && !path.endsWith(".pyc");
  }
  for (const { name, source } of sources) {
    cpSync(source, join(destinationRoot, name), copyOptions);
  }
  if (!sources.length) {
    rmSync(destinationRoot, { recursive: true, force: true });
    return null;
  }
  const workflows = join(destinationRoot, "workflows");
  if (existsSync(workflows)) rewriteTreeReferences(workflows, assets, skillRewrites);
  return assets;
}

function escapeRegExp(value) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

// Agent and workflow bodies address Skill scripts as `skills/<name>/...`, which resolves
// inside the plugin tree but not from a user project, where Skills are installed under the
// tool's own Skills directory. Build one rewrite per Skill that actually resolved, so that
// prose such as "put the file in skills/" is left alone.
function skillPathRewrites(resolvedSkills, skillsDir) {
  if (!skillsDir || !resolvedSkills?.length) return null;
  return resolvedSkills.map((skill) => ({
    pattern: new RegExp(`(^|[\\s"'\`(])skills/${escapeRegExp(skill.name)}/`, "gm"),
    installed: `${join(skillsDir, skill.name)}/`,
  }));
}

function rewritePluginReferences(markdown, assets, skillRewrites) {
  let rewritten = markdown;
  for (const { pattern, installed } of skillRewrites ?? []) {
    rewritten = rewritten.replace(pattern, (match, prefix) => `${prefix}${installed}`);
  }
  if (!assets) return rewritten;
  const referenceRoot = assets.referenceRoot ?? assets.relativeRoot;
  return rewritten
    .replaceAll("../workflows/", "workflows/")
    .replaceAll("workflows/", `${referenceRoot}/workflows/`)
    .replace(/\]\((?:\.\/)?(state_updates\.md(?:#[^\s)]*)?)\)/g,
      (_, document) => `](${assets.relativeRoot}/${document})`)
    .replace(/\]\((?:\.\/)?agents\/([^\s)]+\.md(?:#[^\s)]*)?)\)/g,
      (_, agent) => `](${referenceRoot}/agents/${agent})`);
}

function rewriteTreeReferences(root, assets, skillRewrites) {
  for (const entry of readdirSync(root, { withFileTypes: true })) {
    const path = join(root, entry.name);
    if (entry.isDirectory()) {
      rewriteTreeReferences(path, assets, skillRewrites);
      continue;
    }
    if (!entry.isFile() || !/\.(?:md|txt|sh|py|json|ya?ml)$/i.test(entry.name)) continue;
    const current = readFileSync(path, "utf8");
    const rewritten = rewritePluginReferences(current, assets, skillRewrites);
    if (rewritten !== current) writeFileSync(path, rewritten);
  }
}

function toolConfigDir(target, tool) {
  const layout = TOOL_DIRECTORIES[tool];
  return layout.configDirs
    .map((name) => join(target, name))
    .find((path) => existsSync(path)) ?? join(target, layout.defaultConfigDir);
}

function toolSkillsDir(target, tool) {
  const skillsDir = TOOL_DIRECTORIES[tool].skillsDir;
  if (skillsDir) return join(target, ...skillsDir);
  return join(toolConfigDir(target, tool), "skills");
}

function toolAgentsDir(target, tool) {
  return join(toolConfigDir(target, tool), "agents");
}

function resolveSkills(plugin, pluginDir) {
  const skills = new Map();
  const addSkill = (source) => {
    const skillPath = join(source, "SKILL.md");
    if (!existsSync(skillPath)) fail(`skill is missing SKILL.md: ${source}`);
    const name = readFileSync(skillPath, "utf8").match(/^name:\s*([^\r\n]+)$/m)?.[1]?.trim();
    if (!name) fail(`skill is missing a frontmatter name: ${skillPath}`);
    validateInstallName(name, "Skill name");
    const key = process.platform === "win32" ? name.toLowerCase() : name;
    const existing = skills.get(key);
    if (existing && realpathSync(existing.source) !== realpathSync(source)) {
      fail(`duplicate Skill name in ${pluginDir}: ${name} (${existing.source}, ${source})`);
    }
    skills.set(key, { name, source });
  };

  for (const relativeSkill of plugin.skills ?? []) {
    addSkill(resolve(pluginDir, relativeSkill));
  }

  const localSkills = join(pluginDir, "skills");
  if (existsSync(localSkills)) {
    for (const entry of readdirSync(localSkills, { withFileTypes: true })) {
      if (entry.isDirectory() && existsSync(join(localSkills, entry.name, "SKILL.md"))) {
        addSkill(join(localSkills, entry.name));
      }
    }
  }
  for (const entry of readdirSync(pluginDir, { withFileTypes: true })) {
    const source = join(pluginDir, entry.name);
    if (entry.isDirectory() && existsSync(join(source, "SKILL.md"))) addSkill(source);
  }

  return [...skills.values()];
}

function resolveSourceSkills(repositoryRoot, sourceDefinition, sharedSkillsRoot = null) {
  const skills = new Map();
  const addSkill = (source, label) => {
    const skillPath = join(source, "SKILL.md");
    if (!existsSync(skillPath)) fail(`skill is missing SKILL.md: ${source}`);
    const name = readFileSync(skillPath, "utf8").match(/^name:\s*([^\r\n]+)$/m)?.[1]?.trim();
    if (!name) fail(`skill is missing a frontmatter name: ${skillPath}`);
    validateInstallName(name, "Skill name");
    if (skills.has(name)) fail(`duplicate Skill name in ${label}: ${name}`);
    skills.set(name, source);
  };

  for (const relativeSkill of sourceDefinition.skills) {
    const source = resolveSkillSource(repositoryRoot, sourceDefinition, relativeSkill, sharedSkillsRoot);
    addSkill(source, sourceDefinition.definitionPath);
  }

  // Self-contained workflow skills shipped inside plugins-official/<id>/skills/.
  const selfContainedRoot = join(sourceDefinition.pluginRoot, "skills");
  if (existsSync(selfContainedRoot)) {
    for (const entry of readdirSync(selfContainedRoot, { withFileTypes: true })) {
      if (entry.isDirectory() && existsSync(join(selfContainedRoot, entry.name, "SKILL.md"))) {
        addSkill(join(selfContainedRoot, entry.name), "self-contained skills");
      }
    }
  }

  return [...skills.entries()].map(([name, source]) => ({ name, source }));
}

function parseAgent(markdown) {
  const match = markdown.match(/^---\r?\n([\s\S]*?)\r?\n---\r?\n([\s\S]*)$/);
  const frontmatter = match?.[1] ?? "";
  const body = (match?.[2] ?? markdown).trim();
  const name = frontmatter.match(/^name:\s*(.+)$/m)?.[1]?.trim();
  const description = frontmatter.match(/^description:\s*(.+)$/m)?.[1]?.trim();
  if (!name || !description) fail("agent markdown requires name and description frontmatter");
  validateInstallName(name, "agent name");
  return { name, description, body };
}

function installAgents(pluginDir, plugin, tool, target, assets, agentsDirOverride, skillRewrites) {
  const agentsDir = agentsDirOverride ?? toolAgentsDir(target, tool);
  mkdirSync(agentsDir, { recursive: true });
  const installed = [];

  for (const relativeAgent of plugin.agents ?? []) {
    const source = resolve(pluginDir, relativeAgent);
    const markdown = rewritePluginReferences(readFileSync(source, "utf8"), assets, skillRewrites);
    const agent = parseAgent(markdown);
    if (tool !== "codex") {
      const destination = join(agentsDir, `${agent.name}.md`);
      rmSync(destination, { recursive: true, force: true });
      writeFileSync(destination, markdown);
      installed.push(destination);
      continue;
    }

    const destination = join(agentsDir, `${agent.name}.toml`);
    const toml = [
      `name = ${JSON.stringify(agent.name)}`,
      `description = ${JSON.stringify(agent.description)}`,
      `developer_instructions = ${JSON.stringify(agent.body)}`,
      "",
    ].join("\n");
    writeFileSync(destination, toml);
    installed.push(destination);
  }
  return installed;
}

function installInstructionsFrom(source, pluginName, target, tool, assets, skillRewrites) {
  const markers = instructionMarkers(pluginName);
  if (!existsSync(source)) {
    // Retired instructions can remain in either file after switching clients.
    for (const filename of ["AGENTS.md", "CLAUDE.md"]) {
      const path = join(target, filename);
      if (!existsSync(path)) continue;
      const current = readFileSync(path, "utf8");
      const block = new RegExp(`${escapeRegExp(markers.start)}[\\s\\S]*?${escapeRegExp(markers.end)}`, "g");
      const cleaned = current.replace(block, "");
      if (cleaned === current) continue;
      const temporary = `${path}.${process.pid}.tmp`;
      writeFileSync(temporary, cleaned);
      renameSync(temporary, path);
    }
    return null;
  }
  const destination = join(target, tool === "claude" ? "CLAUDE.md" : "AGENTS.md");
  const current = existsSync(destination) ? readFileSync(destination, "utf8") : "";
  const pluginInstructions = rewritePluginReferences(readFileSync(source, "utf8"), assets, skillRewrites).trim();
  const block = `${markers.start}\n\n${pluginInstructions}\n\n${markers.end}`;
  const managed = new RegExp(`${escapeRegExp(markers.start)}[\\s\\S]*?${escapeRegExp(markers.end)}`, "g");
  let replaced = false;
  const updated = current.replace(managed, () => {
    if (replaced) return "";
    replaced = true;
    return block;
  });
  const temporary = `${destination}.${process.pid}.tmp`;
  writeFileSync(temporary, replaced ? updated : `${current}${current ? "\n\n" : ""}${block}\n`);
  renameSync(temporary, destination);
  return destination;
}

function installInstructions(pluginDir, plugin, target, tool, assets, skillRewrites) {
  return installInstructionsFrom(join(pluginDir, "AGENTS.md"), plugin.name, target, tool, assets, skillRewrites);
}

function updateInstallRegistry(path, record) {
  let registry = { schemaVersion: 2, plugins: [] };
  if (existsSync(path)) {
    const existing = readJson(path);
    if (existing?.schemaVersion === 2 && Array.isArray(existing.plugins)) registry = existing;
  }
  const index = registry.plugins.findIndex((plugin) => plugin?.plugin === record.plugin);
  if (index === -1) registry.plugins.push(record);
  else registry.plugins[index] = record;
  registry.plugins.sort((left, right) => left.plugin.localeCompare(right.plugin));
  writeJsonAtomic(path, registry);
}

function replaceStrings(value, replacement) {
  if (typeof value === "string") return value.replaceAll("${CLAUDE_PLUGIN_ROOT}", replacement);
  if (Array.isArray(value)) return value.map((entry) => replaceStrings(entry, replacement));
  if (!value || typeof value !== "object") return value;
  return Object.fromEntries(Object.entries(value).map(([key, entry]) => [key, replaceStrings(entry, replacement)]));
}

function installClaudeHooksFrom(hooksDir, target, tool, destinationRoot) {
  if (!["claude", "codex"].includes(tool)) return null;
  const definitionPath = join(hooksDir, tool === "codex" ? "codex-hooks.json" : "hooks.json");
  if (!existsSync(definitionPath)) return null;

  const configDir = toolConfigDir(target, tool);
  const settingsPath = join(configDir, tool === "codex" ? "hooks.json" : "settings.json");
  const existing = existsSync(settingsPath) ? readJson(settingsPath) : {};
  const definition = replaceStrings(readJson(definitionPath), destinationRoot);
  existing.hooks ??= {};
  for (const [event, entries] of Object.entries(definition.hooks ?? {})) {
    // Replace this plugin's handlers even when a matcher changed on upgrade.
    // Other handlers in the same group belong to the user and must survive.
    const current = (Array.isArray(existing.hooks[event]) ? existing.hooks[event] : []).flatMap((group) => {
      const hooks = (group.hooks ?? []).filter((hook) =>
        !hook.command?.includes(`${destinationRoot}/hooks/`));
      return hooks.length ? [{ ...group, hooks }] : [];
    });
    const known = new Set(current.map((entry) => JSON.stringify(entry)));
    for (const entry of entries) {
      const serialized = JSON.stringify(entry);
      if (!known.has(serialized)) current.push(entry);
      known.add(serialized);
    }
    existing.hooks[event] = current;
  }
  writeJsonAtomic(settingsPath, existing);
  return settingsPath;
}

function installClaudeHooks(pluginDir, target, tool, assets) {
  if (!assets) return null;
  return installClaudeHooksFrom(join(pluginDir, "hooks"), target, tool, assets.destinationRoot);
}

function pathExists(path) {
  try {
    lstatSync(path);
    return true;
  } catch {
    return false;
  }
}

function retireInstalledSkills(definition, plugin, target, tool, resolvedSkills) {
  const names = definition.retiredSkills ?? [];
  if (!Array.isArray(names)) fail("retiredSkills must be an array of Skill names");
  const registryPath = join(toolConfigDir(target, tool), "cannbot-plugin.json");
  if (!existsSync(registryPath)) return;
  const records = readJson(registryPath).plugins ?? [];
  const previous = records.find((record) => record.plugin === plugin.name);
  for (const name of names) {
    validateInstallName(name, "retired Skill");
    if (resolvedSkills.some((skill) => skill.name === name)) fail(`active Skill is marked retired: ${name}`);
    const destination = join(toolSkillsDir(target, tool), name);
    const installedPath = relative(target, destination);
    if (!previous?.skills?.includes(installedPath) || !pathExists(destination)) continue;
    // Several clients can discover the same physical Skill directory. Check
    // their registries before removing a path that another plugin still owns.
    const otherRegistries = new Set(TOOL_NAMES.flatMap((client) =>
      TOOL_DIRECTORIES[client].configDirs.map((dir) => join(target, dir, "cannbot-plugin.json"))));
    const sharedOwner = [...otherRegistries].some((path) => {
      if (!existsSync(path)) return false;
      const entries = readJson(path).plugins ?? [];
      return entries.some((record) => record.plugin !== plugin.name && record.skills?.some((entry) => {
        const candidate = resolve(target, entry);
        return candidate === resolve(destination)
          || (existsSync(candidate) && existsSync(destination) && realpathSync(candidate) === realpathSync(destination));
      }));
    });
    if (sharedOwner) continue;
    // Keep any local edits, including copied package installs, outside discovery.
    const backup = join(target, ".cannbot", "retired-skills", plugin.name, tool, `${name}-${Date.now()}`);
    mkdirSync(dirname(backup), { recursive: true });
    if (lstatSync(destination).isSymbolicLink()) {
      // Store the original absolute target so moving a relative symlink remains valid.
      const source = resolve(dirname(destination), readlinkSync(destination));
      symlinkSync(source, backup, "dir");
      unlinkSync(destination);
    } else {
      renameSync(destination, backup);
    }
    console.log(`  retired Skill preserved at: ${backup}`);
  }
}

function repositoryIdentity(url) {
  return url.replace(/^git@gitcode\.com:/, "https://gitcode.com/").replace(/\.git$/, "").replace(/\/$/, "");
}

function dependencyExposePath(target, exposure, definitionPath) {
  if (typeof exposure !== "string" || isAbsolute(exposure)) {
    fail(`invalid dependency expose path in ${definitionPath}: ${exposure}`);
  }
  const destination = resolve(target, exposure);
  const outside = (root, candidate) => {
    const pathFromRoot = relative(root, candidate);
    return pathFromRoot === ".." || pathFromRoot.startsWith(`..${sep}`) || isAbsolute(pathFromRoot);
  };
  if (destination === resolve(target) || outside(target, destination)) {
    fail(`dependency expose path escapes its project target in ${definitionPath}: ${exposure}`);
  }
  // Follow existing parents, but not the final link: replacing that link is
  // intentional, even when it currently points outside the project.
  let parent = dirname(destination);
  while (!pathExists(parent)) parent = dirname(parent);
  if (outside(realpathSync(target), realpathSync(parent))) {
    fail(`dependency expose parent escapes its project target in ${definitionPath}: ${exposure}`);
  }
  return destination;
}

function exposeDependency(source, destination) {
  if (pathExists(destination)) {
    if (lstatSync(destination).isSymbolicLink()) {
      unlinkSync(destination);
    } else {
      console.warn(`cannbot: dependency path already exists, keeping it unchanged: ${destination}`);
      return false;
    }
  }
  const linkTarget = process.platform === "win32" ? resolve(source) : relative(dirname(destination), source) || ".";
  symlinkSync(linkTarget, destination, process.platform === "win32" ? "junction" : "dir");
  return true;
}

function updateDependencyRef(destination, reference, target) {
  if (typeof reference !== "string" || reference.startsWith("-")) return false;
  const branch = `refs/heads/${reference}`;
  const valid = spawnSync("git", ["check-ref-format", branch], { stdio: "ignore" });
  if (valid.status !== 0) return false;
  // Match clone --branch: prefer a branch over a same-named tag, and keep
  // its upstream so a later install without ref can still pull normally.
  const remote = spawnSync("git", ["-C", destination, "ls-remote", "--exit-code", "--heads", "origin", branch],
    { encoding: "utf8" });
  if (remote.status === 0) {
    const tracking = `refs/remotes/origin/${reference}`;
    const mapping = `${branch}:${tracking}`;
    if (!tryRun("git", ["-C", destination, "fetch", "origin", mapping], target)) return false;
    const config = spawnSync("git", ["-C", destination, "config", "--get-all", "remote.origin.fetch"],
      { encoding: "utf8" });
    const mappings = (config.stdout ?? "").trim().split(/\r?\n/).map((value) => value.replace(/^\+/, ""));
    if (!mappings.includes(mapping) && !mappings.includes("refs/heads/*:refs/remotes/origin/*")
      && !tryRun("git", ["-C", destination, "remote", "set-branches", "--add", "origin", reference], target)) return false;
    const local = spawnSync("git", ["-C", destination, "show-ref", "--verify", "--quiet", branch]);
    const checkout = local.status === 0
      ? ["-C", destination, "checkout", reference]
      : ["-C", destination, "checkout", "--track", "-b", reference, tracking];
    return tryRun("git", checkout, target)
      && tryRun("git", ["-C", destination, "merge", "--ff-only", tracking], target);
  }
  if (remote.status !== 2) return false;
  return tryRun("git", ["-C", destination, "fetch", "origin", `refs/tags/${reference}`], target)
    && tryRun("git", ["-C", destination, "checkout", "--detach", "FETCH_HEAD"], target);
}

function isSymbolicLink(path) {
  try {
    return lstatSync(path).isSymbolicLink();
  } catch {
    return false;
  }
}

function runMarkdownCleaner(dependency, skills, directory, target) {
  if (!dependency.cleanMarkdownWithSkill) return;
  const cleanerSkill = Array.isArray(skills)
    ? skills.find((skill) => skill.name === dependency.cleanMarkdownWithSkill)
    : null;
  const cleaner = cleanerSkill
    ? join(cleanerSkill.source, "scripts", "clean_markdown.py")
    : null;
  if (cleaner && existsSync(cleaner)) {
    const cleaned = tryRun("python3", [cleaner, "--dir", directory, "--no-backup", "--quiet"], target);
    if (!cleaned) console.warn(`cannbot: markdown cleanup failed for ${dependency.name}`);
  } else {
    console.warn(`cannbot: cleanup Skill is unavailable: ${dependency.cleanMarkdownWithSkill}`);
  }
}

function dependencyLinkTarget(dependencyRoot, revision) {
  return process.platform === "win32" ? resolve(revision) : relative(dependencyRoot, revision);
}

function activateRevision(dependency, dependencyRoot, revision) {
  const live = join(dependencyRoot, dependency.name);
  if (dependency.name === "cannbot-knowledge" && process.env.CANNBOT_SKIP_KNOWLEDGE_INDEX !== "1") {
    // The consumer builds its index inside the checkout. Keep its files private
    // and let Git share only immutable objects with the project cache.
    const temporary = join(dependencyRoot, `.knowledge-${process.pid}-${Date.now()}`);
    if (!tryRun("git", ["clone", "--local", "--quiet", "--", revision, temporary], dependencyRoot)) return false;
    if (isSymbolicLink(live)) unlinkSync(live);
    renameSync(temporary, live);
    return true;
  }
  const link = join(dependencyRoot, `.${dependency.name}.${process.pid}.link`);
  if (isSymbolicLink(link)) unlinkSync(link);
  symlinkSync(dependencyLinkTarget(dependencyRoot, revision), link, process.platform === "win32" ? "junction" : "dir");
  try {
    renameSync(link, live);
  } catch {
    if (isSymbolicLink(live)) unlinkSync(live);
    renameSync(link, live);
  }
  return true;
}

function sharedRevision(dependency, directory, expected) {
  if (!existsSync(join(directory, ".git")) || isSymbolicLink(directory)) return false;
  const origin = gitOutput(directory, ["config", "--get", "remote.origin.url"]);
  // A configured cleaner rewrites tracked Markdown before publication.
  const paths = dependency.cleanMarkdownWithSkill ? [".", ":(exclude,icase)*.md"] : ["."];
  return origin && repositoryIdentity(origin) === repositoryIdentity(dependency.repository)
    && gitCommit(directory) === expected
    && gitOutput(directory, ["--no-optional-locks", "status", "--porcelain", "--untracked-files=no", "--", ...paths]) === "";
}

function makeReadOnly(root) {
  for (const file of readdirSync(root, { withFileTypes: true })) {
    if (file.name === ".git" || file.isSymbolicLink()) continue;
    const path = join(root, file.name);
    if (file.isDirectory()) makeReadOnly(path);
    else if (file.isFile()) chmodSync(path, lstatSync(path).mode & 0o555);
  }
}

// Shared dependencies keep one immutable checkout per revision next to the
// installed dependency; the dependency path links to the revision checkout so
// a running workflow keeps the revision it was prepared with.
function prepareSharedDependency(dependency, dependencyRoot, skills, target, pendingCleaners = null, projectRoot = null) {
  const live = join(dependencyRoot, dependency.name);
  let sharedRoot = join(dependencyRoot, ".shared", dependency.name);
  if (dependency.name === "cannbot-knowledge" && pathExists(live) && !isSymbolicLink(live)) {
    // A failed consumer may have left an unindexed checkout with local work.
    return existsSync(join(live, ".git"));
  }
  if (projectRoot) {
    validateInstallName(dependency.name, "dependency");
    // Never promote a user checkout (possibly dirty) into a project cache.
    if (pathExists(live) && !isSymbolicLink(live)) {
      console.warn(`cannbot: preserving existing task-local checkout at ${live}`);
      return existsSync(join(live, ".git"));
    }
    const key = createHash("sha256").update(repositoryIdentity(dependency.repository)).digest("hex").slice(0, 16);
    sharedRoot = dependencyExposePath(projectRoot,
      join(".cannbot", "dependencies", "ops-perf-optimize", ".shared", dependency.name, key), "CANNBOT_PROJECT_ROOT");
    if (isSymbolicLink(sharedRoot)) fail(`project cache cannot be a symlink: ${sharedRoot}`);
    const ref = dependency.ref ? `refs/heads/${dependency.ref}` : "HEAD";
    const remote = gitOutput(target, ["ls-remote", "--", dependency.repository, ref]);
    const sha = remote?.split("\n").find((line) => line.endsWith(`\t${ref}`))?.split("\t")[0];
    if (sha && /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(sha)) {
      const revision = join(sharedRoot, "rev-" + sha);
      if (sharedRevision(dependency, revision, sha)) {
        return activateRevision(dependency, dependencyRoot, revision);
      }
    }
  }
  mkdirSync(sharedRoot, { recursive: true });
  if (pathExists(live) && !isSymbolicLink(live)) {
    // Pin the existing checkout as a revision instead of downloading it again.
    const head = spawnSync("git", ["-C", live, "rev-parse", "--short=12", "HEAD"], { encoding: "utf8" });
    const sha = head.status === 0 ? head.stdout.trim() : "";
    if (!sha) {
      console.warn(`cannbot: ${dependency.name} is not a Git checkout; shared setup skipped`);
      return false;
    }
    let revision = join(sharedRoot, "rev-" + sha);
    if (pathExists(revision)) revision = join(sharedRoot, `rev-${sha}-${Date.now()}`);
    renameSync(live, revision);
    symlinkSync(dependencyLinkTarget(dependencyRoot, revision), live, process.platform === "win32" ? "junction" : "dir");
  }
  const temporary = join(sharedRoot, `.tmp-${process.pid}-${Date.now()}`);
  const args = ["clone", "--depth", "1"];
  if (dependency.ref) args.push("--branch", dependency.ref);
  if (dependency.recursive) args.push("--recurse-submodules", "--shallow-submodules");
  args.push(dependency.repository, temporary);
  if (!tryRun("git", args, target)) {
    rmSync(temporary, { recursive: true, force: true });
    return !projectRoot && isSymbolicLink(live) && existsSync(join(live, ".git"));
  }
  const sha = projectRoot ? gitCommit(temporary) : gitOutput(temporary, ["rev-parse", "--short=12", "HEAD"]);
  if (!sha) {
    rmSync(temporary, { recursive: true, force: true });
    console.warn(`cannbot: ${dependency.name} clone has no revision; shared setup skipped`);
    return !projectRoot && isSymbolicLink(live) && existsSync(join(live, ".git"));
  }
  const revision = join(sharedRoot, "rev-" + sha);
  if (pathExists(revision)) {
    rmSync(temporary, { recursive: true, force: true });
    if (projectRoot && !sharedRevision(dependency, revision, sha)) fail(`inconsistent shared revision: ${revision}`);
  } else {
    if (dependency.recursive) {
      const updated = tryRun("git", ["-C", temporary, "submodule", "update", "--init", "--recursive", "--depth", "1"], target);
      if (!updated) console.warn(`cannbot: ${dependency.name} submodule update was incomplete`);
    }
    if (skills) {
      runMarkdownCleaner(dependency, skills, temporary, target);
    }
    if (!projectRoot) {
      renameSync(temporary, revision);
      if (!skills && dependency.cleanMarkdownWithSkill && pendingCleaners) {
        pendingCleaners.push({ dependency, destination: revision });
      }
      return activateRevision(dependency, dependencyRoot, revision);
    }
    const publish = () => {
      makeReadOnly(temporary);
      try {
        renameSync(temporary, revision);
      } catch (error) {
        // A concurrent task may have published the same immutable commit first.
        if (!sharedRevision(dependency, revision, sha)) throw error;
        rmSync(temporary, { recursive: true, force: true });
      }
      return activateRevision(dependency, dependencyRoot, revision);
    };
    if (!skills && dependency.cleanMarkdownWithSkill && pendingCleaners) {
      pendingCleaners.push({ dependency, destination: temporary, publish });
      return activateRevision(dependency, dependencyRoot, temporary);
    }
    return publish();
  }
  return activateRevision(dependency, dependencyRoot, revision);
}

function installedKnowledgeSelection(target) {
  const config = join(target, ".cannbot", "knowledge.env");
  if (!existsSync(config)) return null;
  // Parse assignments as data. Never source a project-owned shell file.
  const parsed = spawnSync(process.env.CANNBOT_PYTHON || "python3", ["-c", `
import json, shlex, sys
from pathlib import Path
values = {}
for line in Path(sys.argv[1]).read_text().splitlines():
    tokens = shlex.split(line, comments=True)
    if tokens and tokens[0] == "export": tokens = tokens[1:]
    for token in tokens:
        key, sep, value = token.partition("=")
        if sep and key in ("CANNBOT_KNOWLEDGE_ROOT", "CANNBOT_KNOWLEDGE_PROFILE"):
            values[key] = value
print(json.dumps(values))
`, config], { encoding: "utf8" });
  if (parsed.status !== 0) throw new Error(`cannot read existing knowledge config: ${config}`);
  const values = JSON.parse(parsed.stdout);
  const root = values.CANNBOT_KNOWLEDGE_ROOT;
  const profile = values.CANNBOT_KNOWLEDGE_PROFILE || "consumer";
  if (!root || !isAbsolute(root) || !existsSync(join(root, "install.sh"))) {
    throw new Error(`existing knowledge root is unavailable; repair ${config} before reinstalling`);
  }
  if (!["consumer", "contributor"].includes(profile)) throw new Error(`invalid knowledge profile in ${config}`);
  return { root: resolve(root), profile };
}

function provisionDependencies(pluginDir, plugin, target, skills) {
  const definitionPath = join(pluginDir, "plugin-install.json");
  if (!existsSync(definitionPath)) return { installed: [], pendingCleaners: [] };
  const definition = readJson(definitionPath);
  const dependencies = Array.isArray(definition.dependencies) ? definition.dependencies : [];
  if (process.env.CANNBOT_SKIP_DEPENDENCY_REPOS === "1") {
    if (dependencies.length) console.log("Skipping dependency repositories (CANNBOT_SKIP_DEPENDENCY_REPOS=1)");
    return { installed: [], pendingCleaners: [] };
  }

  const dependencyRoot = join(target, ".cannbot", "dependencies", plugin.name);
  const project = plugin.name === "ops-perf-optimize" && process.env.CANNBOT_PROJECT_ROOT;
  const projectRoot = project ? realpathSync(project) : null;
  let parent = resolve(target);
  while (!pathExists(parent)) parent = dirname(parent);
  if (projectRoot && !isWithin(projectRoot, realpathSync(parent))) {
    fail("CANNBOT_PROJECT_ROOT must contain the installation target");
  }
  mkdirSync(target, { recursive: true });
  dependencyExposePath(target, join(".cannbot", "dependencies", plugin.name, "checkout"), definitionPath);
  mkdirSync(dependencyRoot, { recursive: true });
  const installed = [];
  const pendingCleaners = [];
  for (const dependency of dependencies) {
    if (!dependency?.name || !dependency?.repository || /[\\/]/.test(dependency.name)) {
      fail(`invalid dependency in ${definitionPath}`);
    }
    if (dependency.required !== undefined && typeof dependency.required !== "boolean") {
      fail(`invalid dependency required flag in ${definitionPath}`);
    }
    if (dependency.requiredPaths !== undefined && !Array.isArray(dependency.requiredPaths)) {
      fail(`invalid dependency requiredPaths in ${definitionPath}`);
    }
    let selection = null;
    if (dependency.name === "cannbot-knowledge") {
      try {
        selection = installedKnowledgeSelection(target);
      } catch (error) {
        fail(error.message);
      }
    }
    const exposedPath = dependency.expose
      ? dependencyExposePath(target, dependency.expose, definitionPath)
      : null;
    if (selection && realpathSync(selection.root).split(sep).includes(".shared")) {
      const live = join(dependencyRoot, dependency.name);
      if (pathExists(live) && !isSymbolicLink(live)) fail("cannot replace existing knowledge checkout");
      if (process.env.CANNBOT_SKIP_KNOWLEDGE_INDEX !== "1") {
        if (!activateRevision(dependency, dependencyRoot, realpathSync(selection.root))) {
          fail("cannot prepare private knowledge checkout");
        }
        selection.root = live;
      }
    }
    const destination = selection?.root ?? join(dependencyRoot, dependency.name);
    const linked = isSymbolicLink(destination);
    const shared = dependency.shared === true;
    let available = existsSync(join(destination, ".git"));
    if (selection) {
      // Reuse the user's checkout without fetching or replacing it.
      available = true;
    } else if (shared) {
      available = prepareSharedDependency(dependency, dependencyRoot, skills, target, pendingCleaners, projectRoot);
    } else if (linked) {
      // A link prepared by another plugin or by a shared revision owns the
      // checkout; updating it in place would change an already frozen run.
    } else if (available) {
      const remote = spawnSync("git", ["-C", destination, "remote", "get-url", "origin"], { encoding: "utf8" });
      if (remote.status !== 0 || repositoryIdentity(remote.stdout.trim()) !== repositoryIdentity(dependency.repository)) {
        console.warn(`cannbot: ${dependency.name} has an unexpected origin; update skipped`);
        available = false;
      } else {
        const updated = dependency.ref
          ? updateDependencyRef(destination, dependency.ref, target)
          : tryRun("git", ["-C", destination, "pull", "--ff-only"], target);
        if (!updated) console.warn(`cannbot: failed to update ${dependency.name}; using the existing checkout`);
      }
    } else if (pathExists(destination)) {
      console.warn(`cannbot: ${dependency.name} exists but is not a Git checkout; clone skipped`);
    } else {
      const args = ["clone", "--depth", "1"];
      if (dependency.ref) args.push("--branch", dependency.ref);
      if (dependency.recursive) args.push("--recurse-submodules", "--shallow-submodules");
      args.push(dependency.repository, destination);
      available = tryRun("git", args, target);
      if (!available && !dependency.required) console.warn(`cannbot: failed to clone ${dependency.name}; continuing without it`);
    }
    if (!available) {
      if (dependency.required) fail(`required dependency ${dependency.name} is unavailable`);
      continue;
    }
    if (!shared && !linked && dependency.recursive) {
      const updated = tryRun("git", ["-C", destination, "submodule", "update", "--init", "--recursive", "--depth", "1"], target);
      if (!updated) console.warn(`cannbot: ${dependency.name} submodule update was incomplete`);
      if (!updated && dependency.required) fail(`required dependency ${dependency.name} submodule update failed`);
    }
    for (const requiredPath of dependency.requiredPaths ?? []) {
      const path = dependencyAssetPath(destination, requiredPath, "requiredPaths", definitionPath);
      if (!existsSync(path) || !lstatSync(path).isFile() || lstatSync(path).size === 0) {
        fail(`required dependency ${dependency.name} is missing required file: ${requiredPath}`);
      }
    }
    if (!selection && !shared && !linked && dependency.cleanMarkdownWithSkill) {
      if (!skills) {
        pendingCleaners.push({ dependency, destination });
      } else {
        runMarkdownCleaner(dependency, skills, destination, target);
      }
    }
    if (exposedPath) exposeDependency(destination, exposedPath);
    installed.push({
      dependency,
      destination,
      definitionPath,
      path: relative(target, destination),
      ...(selection ? { knowledgeProfile: selection.profile } : {}),
    });
  }
  return { installed, pendingCleaners };
}

function applyDependencyCleaners(pending, skills, target) {
  for (const entry of pending ?? []) {
    runMarkdownCleaner(entry.dependency, skills, entry.destination, target);
    entry.publish?.();
  }
}

// ---------------------------------------------------------------------------
// Dependency repository assets (plugin-install.json "assets" declaration).
// A plugin may ship no Skills of its own and instead declare that a dependency
// repository provides them at install time: the dependency checkout carries a
// plugin-assets.json manifest (or the dependency entry inlines the same keys),
// and the installer links/copies the declared Skills, hooks and AGENTS.md into
// the target project. Inline keys in plugin-install.json override the manifest.
// ---------------------------------------------------------------------------

function dependencyAssetPath(checkout, relativePath, label, definitionPath) {
  if (typeof relativePath !== "string" || !relativePath || isAbsolute(relativePath)) {
    fail(`invalid ${label} in ${definitionPath}: ${relativePath}`);
  }
  const resolved = resolve(checkout, relativePath);
  if (!isInside(checkout, resolved)) {
    fail(`${label} escapes its repository checkout in ${definitionPath}: ${relativePath}`);
  }
  return resolved;
}

function dependencyAssetManifest(dependency, checkout, definitionPath) {
  const assets = dependency.assets;
  if (assets === undefined) return null;
  if (!assets || typeof assets !== "object" || Array.isArray(assets)
      || typeof assets.plugin !== "string" || !assets.plugin) {
    fail(`invalid assets declaration in ${definitionPath}: expected {"plugin": "<dir>"}`);
  }
  const pluginRoot = dependencyAssetPath(checkout, assets.plugin, "assets.plugin", definitionPath);
  let manifest = {};
  const manifestPath = join(pluginRoot, "plugin-assets.json");
  if (existsSync(manifestPath)) manifest = readJson(manifestPath);
  const merged = {
    skills: assets.skills ?? manifest.skills ?? null,
    hooks: assets.hooks ?? manifest.hooks ?? null,
    agentsMd: assets.agentsMd ?? manifest.agentsMd ?? null,
  };
  if (!merged.skills && !merged.hooks && !merged.agentsMd) {
    console.log(`  note: ${dependency.name} declares assets but ${manifestPath} is absent; skipped`);
    return null;
  }
  return { pluginRoot, ...merged };
}

function installDependencySkills(manifest, checkout, target, tool, record, definitionPath) {
  if (!manifest.skills) return;
  const { dir, names } = manifest.skills;
  if (typeof dir !== "string" || !Array.isArray(names)
      || !names.length || names.some((name) => typeof name !== "string" || /[\\/]/.test(name))) {
    fail(`invalid assets.skills in ${definitionPath}: expected {"dir": "<dir>", "names": ["<name>"]}`);
  }
  const skillsRoot = dependencyAssetPath(checkout, dir, "assets.skills.dir", definitionPath);
  const skillsDir = toolSkillsDir(target, tool);
  mkdirSync(skillsDir, { recursive: true });
  for (const name of names) {
    const source = join(skillsRoot, name);
    if (!existsSync(join(source, "SKILL.md"))) {
      fail(`dependency Skill is missing SKILL.md: ${source} (${definitionPath})`);
    }
    installSkill(source, join(skillsDir, name), "symlink");
    record.skills.push(name);
  }
}

function installDependencyHooks(manifest, checkout, target, tool, plugin, record, definitionPath) {
  if (!manifest.hooks) return;
  if (typeof manifest.hooks.dir !== "string") {
    fail(`invalid assets.hooks in ${definitionPath}: expected {"dir": "<dir>"}`);
  }
  const hooksSource = dependencyAssetPath(checkout, manifest.hooks.dir, "assets.hooks.dir", definitionPath);
  if (!existsSync(hooksSource)) {
    fail(`dependency hooks directory is missing: ${hooksSource} (${definitionPath})`);
  }
  // Same contract as installPluginAssets: hooks land under
  // .cannbot/plugins/<plugin>/hooks and Claude registrations are rewritten to it.
  const destinationRoot = join(target, ".cannbot", "plugins", plugin.name);
  mkdirSync(destinationRoot, { recursive: true });
  const destination = join(destinationRoot, "hooks");
  rmSync(destination, { recursive: true, force: true });
  cpSync(hooksSource, destination, { recursive: true, dereference: true });
  installClaudeHooksFrom(hooksSource, target, tool, destinationRoot);
  record.hooks = true;
}

function installDependencyInstructions(manifest, checkout, target, tool, plugin, record, definitionPath) {
  if (!manifest.agentsMd) return;
  const source = dependencyAssetPath(checkout, manifest.agentsMd, "assets.agentsMd", definitionPath);
  if (!existsSync(source)) {
    fail(`dependency AGENTS.md is missing: ${source} (${definitionPath})`);
  }
  const skillsDir = toolSkillsDir(target, tool);
  const skillRewrites = skillPathRewrites(record.skills.map((name) => ({ name })), skillsDir);
  const relativeRoot = `.cannbot/plugins/${plugin.name}`;
  installInstructionsFrom(source, plugin.name, target, tool,
    { destinationRoot: join(target, relativeRoot), relativeRoot }, skillRewrites);
  record.agentsMd = true;
}

function installDependencyAssets(provisioned, plugin, target, tool) {
  const installed = [];
  for (const { dependency, destination, definitionPath } of provisioned) {
    const manifest = dependencyAssetManifest(dependency, destination, definitionPath);
    if (!manifest) continue;
    const record = { dependency: dependency.name, skills: [], hooks: false, agentsMd: false };
    installDependencySkills(manifest, destination, target, tool, record, definitionPath);
    installDependencyHooks(manifest, destination, target, tool, plugin, record, definitionPath);
    installDependencyInstructions(manifest, destination, target, tool, plugin, record, definitionPath);
    installed.push(record);
  }
  return installed;
}

function loadCodexMarketplace() {
  const userHome = resolve(process.env.HOME || homedir());
  const marketplacePath = join(userHome, ".agents", "plugins", "marketplace.json");
  const marketplace = existsSync(marketplacePath)
    ? readJson(marketplacePath)
    : { name: "personal", interface: { displayName: "Personal" }, plugins: [] };
  if (!marketplace || typeof marketplace !== "object" || Array.isArray(marketplace)) {
    fail(`invalid Codex marketplace: ${marketplacePath}`);
  }
  if (typeof marketplace.name !== "string" || !marketplace.name) {
    fail(`Codex marketplace is missing a name: ${marketplacePath}`);
  }
  if (!Array.isArray(marketplace.plugins)) {
    fail(`Codex marketplace plugins must be an array: ${marketplacePath}`);
  }
  return { userHome, marketplacePath, marketplace };
}

function installCodexPlugin(plugin, skills, target, skillInstallMode, context) {
  // Distinct project targets still publish into one user marketplace.
  const lock = join(dirname(context.marketplacePath), ".cannbot-install.lock");
  mkdirSync(dirname(lock), { recursive: true });
  const deadline = Date.now() + 60000;
  const wait = new Int32Array(new SharedArrayBuffer(4));
  for (;;) {
    try {
      mkdirSync(lock);
      break;
    } catch (error) {
      if (error.code !== "EEXIST") throw error;
      if (Date.now() >= deadline) fail(`Codex marketplace remains locked: ${lock}`);
      Atomics.wait(wait, 0, 0, 50);
    }
  }
  const unlock = () => rmdirSync(lock);
  process.once("exit", unlock);
  try {
    // Read after acquisition so another plugin's registration is preserved.
    return publishCodexPlugin(plugin, skills, target, skillInstallMode);
  } finally {
    process.off("exit", unlock);
    unlock();
  }
}

function publishCodexPlugin(plugin, skills, target, skillInstallMode) {
  const { userHome, marketplacePath, marketplace } = loadCodexMarketplace();
  const pluginRoot = join(userHome, "plugins", plugin.name);
  const pluginSkills = join(pluginRoot, "skills");
  if (isSymbolicLink(pluginRoot)) unlinkSync(pluginRoot);
  else rmSync(pluginRoot, { recursive: true, force: true });
  mkdirSync(pluginSkills, { recursive: true });
  for (const skill of skills) {
    installSkill(skill.source, join(pluginSkills, skill.name), skillInstallMode);
  }

  const developerName = plugin.author?.name || "CANNBot";
  const displayName = `CANNBot ${plugin.name
    .split("-")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ")}`;
  const manifest = {
    name: plugin.name,
    version: `${plugin.version}+codex.${PACKAGE_CACHEBUSTER}`,
    description: plugin.description,
    author: { name: developerName },
    homepage: plugin.homepage,
    repository: plugin.repository,
    license: plugin.license,
    keywords: [...new Set(["cannbot", ...(plugin.keywords ?? [])])],
    skills: "./skills/",
    interface: {
      displayName,
      shortDescription: plugin.description.slice(0, 120),
      longDescription: plugin.description,
      developerName,
      category: "Productivity",
      capabilities: ["Skills", "Agents"],
      defaultPrompt: [`Use ${plugin.name} for this task.`],
    },
  };
  writeJsonAtomic(join(pluginRoot, ".codex-plugin", "plugin.json"), manifest);

  marketplace.interface ??= { displayName: "Personal" };
  const entry = {
    name: plugin.name,
    source: { source: "local", path: `./plugins/${plugin.name}` },
    policy: { installation: "AVAILABLE", authentication: "ON_INSTALL" },
    category: "Productivity",
  };
  const existingIndex = marketplace.plugins.findIndex((candidate) => candidate?.name === plugin.name);
  if (existingIndex === -1) marketplace.plugins.push(entry);
  else marketplace.plugins[existingIndex] = entry;
  writeJsonAtomic(marketplacePath, marketplace);

  if (process.env.CANNBOT_SKIP_CODEX_PLUGIN_ADD !== "1") {
    const result = run("codex", ["plugin", "add", `${plugin.name}@${marketplace.name}`, "--json"],
      target, ["ignore", "pipe", "inherit"]);
    process.stdout.write(result.stdout);
    if (skillInstallMode === "symlink") {
      const { installedPath } = JSON.parse(result.stdout);
      // Codex's cache copy can omit source symlinks. Keep the same live links
      // at the path it actually loads, without copying the Skill trees.
      for (const skill of skills) {
        const cached = join(installedPath, "skills", skill.name);
        if (!pathExists(cached)) installSkill(skill.source, cached, skillInstallMode);
      }
    }
  }
  return { pluginRoot, marketplacePath, marketplaceName: marketplace.name };
}

function assertCodexInputsOutsidePluginRoot(plugin, target, pluginDir, skills) {
  const canonicalPath = (path) => {
    let current = resolve(path);
    const missing = [];
    while (!pathExists(current)) {
      const parent = dirname(current);
      if (parent === current) fail(`cannot resolve path: ${path}`);
      missing.unshift(basename(current));
      current = parent;
    }
    if (!existsSync(current) && lstatSync(current).isSymbolicLink()) {
      return resolve(canonicalPath(dirname(current)), basename(current), ...missing);
    }
    return resolve(realpathSync(current), ...missing);
  };
  const pluginRoot = canonicalPath(join(resolve(process.env.HOME || homedir()), "plugins", plugin.name));
  const inputs = [
    { input: target },
    { input: pluginDir },
    ...skills.map((skill) => ({ input: skill.source, recursive: true })),
  ];
  for (const { input, recursive } of inputs) {
    const inputPath = canonicalPath(input);
    const paths = [relative(pluginRoot, inputPath)];
    if (recursive) paths.push(relative(inputPath, pluginRoot));
    if (paths.some((path) => path === "" || (path !== ".." && !path.startsWith(`..${sep}`) && !isAbsolute(path)))) {
      fail(`Codex plugin output overlaps an installation input: ${input}`);
    }
  }
}

function installOpenCodePlugin(target) {
  if (process.env.CANNBOT_SKIP_OPENCODE_PLUGIN_ADD !== "1") {
    const result = spawnSync("opencode", ["--version"], { cwd: target, encoding: "utf8" });
    if (result.error) fail(`opencode failed: ${result.error.message}`);
    if (result.status !== 0) fail(`opencode --version exited with status ${result.status}`);
    const version = result.stdout.trim().match(/^(?:opencode\s+)?v?([1-9]\d*)\.\d+\.\d+(?:-[\w.-]+)?(?:\+[\w.-]+)?$/i);
    if (!version) fail("cannot determine OpenCode version; check opencode --version");
    const args = version[1] === "1" ? ["plugin"] : ["plugin", "add"];
    run("opencode", [...args, OPENCODE_PLUGIN_SPEC], target);
  }
  return { package: OPENCODE_PLUGIN_SPEC };
}

// ---------------------------------------------------------------------------
// Workflow runtime assets (skill-driven workflow plugins).
// These mirror the plugins-official/<id>/init.sh "default workspace" behavior so the
// npm install path produces the same runtime scaffolding (permissions,
// settings.json, per-client permission-guard hooks).
// ---------------------------------------------------------------------------

function parseFrontmatterValue(text, key) {
  const match = text.match(new RegExp(`^${key}:\\s*(.+)$`, "m"));
  return match ? match[1].replace(/^["']|["']$/g, "").trim() : "";
}

function parseFrontmatterList(text, key) {
  const block = text.match(new RegExp(`^${key}:\\s*\\n([\\s\\S]*?)(?=^\\S|^---)|^${key}:\\s*\\[([^\\]]*)\\]`, "m"));
  if (!block) return [];
  const body = block[1] ?? block[2] ?? "";
  return body
    .split(/\n|,/)
    .map((line) => line.replace(/^\s*-\s*/, "").replace(/["']/g, "").trim())
    .filter(Boolean);
}

function readFrontmatter(path) {
  const text = readFileSync(path, "utf8");
  const match = text.match(/^---\r?\n([\s\S]*?)\r?\n---/);
  return { text, frontmatter: match ? match[1] : text };
}

function listPluginSkillDirs(pluginDir) {
  const skillsRoot = join(pluginDir, "skills");
  if (!existsSync(skillsRoot)) return [];
  return readdirSync(skillsRoot, { withFileTypes: true })
    .filter((entry) => entry.isDirectory() && entry.name.startsWith("plugin-"))
    .map((entry) => join(skillsRoot, entry.name))
    .filter((dir) => existsSync(join(dir, "SKILL.md")));
}

function flowStages(pluginDir) {
  const flowSkill = join(pluginDir, "skills", "ops-direct-invoke-workflow", "SKILL.md");
  if (!existsSync(flowSkill)) return null;
  const text = readFileSync(flowSkill, "utf8");
  const matches = [...text.matchAll(/^\|\s*[⛔\s]*([0-9][0-9A-Za-z.]*|CP[0-9A-Za-z.]+)\s*\|/gm)];
  return new Set(matches.map((match) => match[1]));
}

function installPermissions(pluginDir, target) {
  const template = join(pluginDir, "skills", "workflow-agent-permissions", "hooks");
  const destination = join(target, ".cannbot", "permissions");
  if (!existsSync(template)) {
    console.log("  note: workflow-agent-permissions hooks template not found; permissions not generated");
    return null;
  }
  if (existsSync(destination) && readdirSync(destination).length) {
    console.log(`  permissions/ already exists (${readdirSync(destination).length} files), keeping workspace config`);
    return destination;
  }
  mkdirSync(destination, { recursive: true });
  for (const entry of readdirSync(template, { withFileTypes: true })) {
    if (entry.isFile() && entry.name.endsWith(".js")) {
      cpSync(join(template, entry.name), join(destination, entry.name));
    }
  }
  console.log(`  permissions/ generated from workflow-agent-permissions skill (${readdirSync(destination).length} files)`);
  return destination;
}

function installRuntimeSettings(pluginDir, target, options) {
  const pluginDirs = listPluginSkillDirs(pluginDir);
  if (pluginDirs.length === 0) return null;

  const stages = flowStages(pluginDir);
  const records = new Map();
  for (const dir of pluginDirs) {
    const { frontmatter } = readFrontmatter(join(dir, "SKILL.md"));
    const name = parseFrontmatterValue(frontmatter, "name") || basename(dir);
    const hook = parseFrontmatterValue(frontmatter, "workflow-hook");
    const stagesCsv = parseFrontmatterList(frontmatter, "workflow-stages");
    const standalone = parseFrontmatterValue(frontmatter, "standalone") === "true";
    if (!hook) {
      console.warn(`  cannbot: plugin ${name}: frontmatter missing workflow-hook, not registered`);
      continue;
    }
    if (!/^(after|before):[0-9A-Za-z]+(\.[0-9A-Za-z]+)*$/.test(hook)) {
      console.warn(`  cannbot: plugin ${name}: invalid workflow-hook '${hook}', not registered`);
      continue;
    }
    const hookTarget = hook.slice(hook.indexOf(":") + 1);
    if (stages && !stages.has(hookTarget)) {
      console.warn(`  cannbot: plugin ${name}: workflow-hook target '${hookTarget}' not found in base flow table, not registered`);
      continue;
    }
    if (!stagesCsv.length) {
      console.warn(`  cannbot: plugin ${name}: frontmatter missing workflow-stages, not registered`);
      continue;
    }
    records.set(name, { hook, stages: stagesCsv, standalone, enabled: true });
  }

  const settingsPath = join(target, ".cannbot", "settings.json");
  let config = {};
  if (existsSync(settingsPath)) {
    try {
      const parsed = readJson(settingsPath);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) config = parsed;
    } catch {
      console.warn(`  cannbot: settings.json 解析失败，将重建: ${settingsPath}`);
    }
  }

  const existingPlugins = config.plugins && !Array.isArray(config.plugins) ? config.plugins : {};
  let surveyed = Boolean(config.surveyed);
  let hasNew = false;
  const plugins = {};
  for (const [name, record] of [...records.entries()].sort(([left], [right]) => left.localeCompare(right))) {
    const old = existingPlugins[name];
    const enabled = old?.enabled ?? true;
    if (!old) hasNew = true;
    plugins[name] = { hook: record.hook, stages: record.stages, standalone: record.standalone, enabled };
  }
  if (hasNew) surveyed = false;

  if (options.pluginEnable) {
    if (!plugins[options.pluginEnable]) {
      fail(`--plugin-enable target not registered: ${options.pluginEnable}`);
    }
    plugins[options.pluginEnable].enabled = options.pluginEnableState === "on";
  }

  const mode = options.mode || config.mode || "interactive";
  const next = {
    version: 2,
    mode,
    surveyed,
    plugins,
    updated_at: new Date().toISOString().replace(/\.\d{3}Z$/, "Z"),
  };
  writeJsonAtomic(settingsPath, next);
  console.log(`  settings.json → ${settingsPath} (mode=${next.mode}, ${Object.keys(plugins).length} plugins)`);
  return settingsPath;
}

export function registerSettingsHook(settingsPath, hookRef, matcher) {
  let existing = {};
  if (existsSync(settingsPath)) {
    try {
      const parsed = readJson(settingsPath);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) existing = parsed;
    } catch {
      console.warn(`  cannbot: ${settingsPath} 解析失败，保留原文件未注册 hook`);
      return false;
    }
  }
  existing.hooks ??= {};
  const groups = Array.isArray(existing.hooks.PreToolUse) ? existing.hooks.PreToolUse : [];
  for (const group of groups) {
    const current = group?.matcher ?? "";
    for (const hook of group?.hooks ?? []) {
      const blob = `${hook.command ?? ""} ${(hook.args ?? []).join(" ")}`;
      if (blob.includes("permission-guard.js")) {
        // A match-all group already covers every required tool.
        if (current === "" || current === "*") return false;
        const present = current.split("|");
        const missing = matcher.split("|").filter((tool) => !present.includes(tool));
        if (missing.length === 0) return false;
        group.matcher = `${current}|${missing.join("|")}`;
        writeJsonAtomic(settingsPath, existing);
        return true;
      }
    }
  }
  groups.push({ matcher, hooks: [{ type: "command", command: "node", args: [hookRef] }] });
  existing.hooks.PreToolUse = groups;
  writeJsonAtomic(settingsPath, existing);
  return true;
}

function installNativeHooks(pluginDir, target, tool, assets) {
  const configDir = toolConfigDir(target, tool);
  if (tool === "claude") {
    const source = join(pluginDir, "hooks", "claude", "permission-guard.js");
    if (!existsSync(source)) return null;
    mkdirSync(join(configDir, "hooks"), { recursive: true });
    cpSync(source, join(configDir, "hooks", "permission-guard.js"));
    registerSettingsHook(
      join(configDir, "settings.json"),
      "${CLAUDE_PROJECT_DIR}/.claude/hooks/permission-guard.js",
      "Write|Edit|MultiEdit|NotebookEdit|Question",
    );
      return join(configDir, "settings.json");
  }
  if (tool === "trae") {
    const source = join(pluginDir, "hooks", "trae", "permission-guard.js");
    if (!existsSync(source)) return null;
    mkdirSync(join(configDir, "hooks"), { recursive: true });
    cpSync(source, join(configDir, "hooks", "permission-guard.js"));
    registerSettingsHook(
      join(configDir, "hooks.json"),
      "${CLAUDE_PROJECT_DIR}/.trae/hooks/permission-guard.js",
      "AskUserQuestion",
    );
    return join(configDir, "hooks.json");
  }
  if (tool === "opencode") {
    const source = join(pluginDir, "hooks", "opencode", "permission-guard.js");
    if (!existsSync(source)) return null;
    mkdirSync(join(configDir, "plugin"), { recursive: true });
    cpSync(source, join(configDir, "plugin", "permission-guard.js"));
    return join(configDir, "plugin", "permission-guard.js");
  }
  console.log(`  note: ${tool} does not support project-level permission-guard hooks; role isolation is prompt-constrained`);
  return null;
}

function installKnowledgeConsumer(provisioned, target, tool, { client = tool, linkSkills, useResolvedRoot } = {}) {
  const knowledge = provisioned.find((entry) => entry.dependency.name === "cannbot-knowledge");
  if (!knowledge) return false;
  if (process.env.CANNBOT_SKIP_KNOWLEDGE_INDEX === "1") {
    console.log("Skipping knowledge consumer setup (CANNBOT_SKIP_KNOWLEDGE_INDEX=1)");
    return false;
  }
  // The knowledge repository owns its runtime, full-checkout Skill links,
  // project config and index lifecycle. Query itself remains read-only.
  const root = useResolvedRoot ? realpathSync(knowledge.destination) : knowledge.destination;
  const installer = join(root, "install.sh");
  const profile = knowledge.knowledgeProfile ?? "consumer";
  const args = [installer, client, target, profile, "--knowledge-root", root, "--skip-repository-update"];
  if (process.env.CANNBOT_SKIP_KNOWLEDGE_RESOURCES === "1") args.push("--skip-resources");
  const unavailable = (reason) => {
    console.warn(`  knowledge consumer: unavailable (${reason}); knowledgeIndex=pending`);
    console.warn(`  repair: bash ${args.map((arg) => `'${arg.replaceAll("'", "'\\''")}'`).join(" ")}`);
    return false;
  };
  if (!existsSync(installer)) return unavailable(`missing installer: ${installer}`);
  console.log("  knowledge consumer: preparing runtime, resources and search index ...");
  const installed = spawnSync("bash", args, { cwd: root, stdio: "inherit", timeout: 1800000 });
  if (installed.status !== 0) {
    return unavailable(installed.error?.message ?? `installer exit ${installed.status}`);
  }
  try {
    for (const name of ["knowledge-query", "ascendc-api-knowledge-query"]) {
      const canonical = join(target, ".agents", "skills", name);
      if (realpathSync(canonical) !== realpathSync(join(root, ".agents", "skills", name))) {
        return unavailable(`${name} does not link to the knowledge checkout`);
      }
    }
    if (!existsSync(join(target, ".cannbot", "knowledge.env"))) {
      return unavailable("missing .cannbot/knowledge.env");
    }
    const selection = installedKnowledgeSelection(target);
    if (realpathSync(selection.root) !== realpathSync(root) || selection.profile !== profile) {
      return unavailable("installer changed the selected knowledge root or profile");
    }
    const query = join(target, ".agents", "skills", "knowledge-query", "scripts", "knowledge_query.py");
    const discovered = spawnSync(process.env.CANNBOT_PYTHON || "python3", [
      query, "discover", "--json",
    ], { cwd: target, encoding: "utf8", timeout: 120000,
      env: { ...process.env, CANNBOT_KNOWLEDGE_ROOT: root, CANNBOT_KNOWLEDGE_PROFILE: profile } });
    if (discovered.status !== 0) {
      return unavailable(discovered.error?.message || discovered.stderr?.trim()
        || discovered.stdout?.trim() || `discover exit ${discovered.status}`);
    }
    const coverage = JSON.parse(discovered.stdout);
    if (coverage.schema_version !== "knowledge-discovery.v1" || !Number.isInteger(coverage.cards)
        || coverage.cards < 0 || realpathSync(coverage.root) !== realpathSync(root)) {
      return unavailable("discover did not confirm the installed knowledge root");
    }
    linkSkills?.(root);
    console.log(`  knowledge index: ready (${coverage.cards} cards; discover verified)`);
    return true;
  } catch (error) {
    return unavailable(error.message);
  }
}

async function install(options, initializing = [], skipInitializer = false) {
  if (options.dryRun) {
    const sourceRoot = options.source ?? process.env.CANNBOT_SOURCE_ROOT ?? process.env.CANNBOT_SKILLS_PATH ?? null;
    const plan = planInstall({
      pluginId: options.pluginId,
      tool: options.tool,
      target: options.target,
      sourceRoot,
      pluginDir: options.pluginDir ?? null,
      bundledRepository: BUNDLED_REPOSITORY,
      skillsOption: options.skills,
      registerNative: options.registerNative !== false,
      toolDirectories: TOOL_DIRECTORIES,
      initializing,
      skipInitializer,
    });
    console.log(options.json ? JSON.stringify(plan, null, 2) : formatInstallPlan(plan));
    if (!plan.ok) process.exitCode = 1;
    return plan;
  }
  if (initializing.includes(options.pluginId)) {
    fail(`plugin initialization cycle: ${[...initializing, options.pluginId].join(" -> ")}`);
  }
  const registerNative = options.registerNative !== false;
  const sourceRoot = options.source ?? process.env.CANNBOT_SOURCE_ROOT ?? process.env.CANNBOT_SKILLS_PATH;
  const sourceRepositoryRoot = sourceRoot ? resolve(sourceRoot) : null;
  const selectedDirectory = options.pluginDir
    ? resolve(sourceRepositoryRoot ?? BUNDLED_REPOSITORY, options.pluginDir)
    : null;
  const sourceDefinition = sourceRepositoryRoot
    ? pluginSourceDefinition(sourceRepositoryRoot, options.pluginId, selectedDirectory)
    : null;
  const pluginDir = resolveBundle(sourceRepositoryRoot, options.pluginId, selectedDirectory);
  const manifestPath = join(pluginDir, ".claude-plugin", "plugin.json");
  if (!existsSync(manifestPath)) {
    fail(`plugin not found: ${options.pluginId}`);
  }
  const plugin = readJson(manifestPath);
  validateInstallName(plugin.name, "plugin manifest name");
  if (plugin.name !== options.pluginId) {
    fail(`plugin name mismatch: requested ${options.pluginId}, manifest declares ${plugin.name}`);
  }
  const installDefinition = join(pluginDir, "plugin-install.json");
  const definition = existsSync(installDefinition) ? readJson(installDefinition) : {};
  if (definition.initializer !== undefined && !skipInitializer) {
    const entry = definition.initializer;
    if (typeof entry !== "string" || !entry || isAbsolute(entry)
      || !isWithin(pluginDir, resolve(pluginDir, entry))
      || !isWithin(realpathSync(pluginDir), realpathSync(resolve(pluginDir, entry)))) {
      fail(`initializer must be a file inside the plugin: ${entry}`);
    }
    const { initialize } = await import(pathToFileURL(resolve(pluginDir, entry)).href);
    if (typeof initialize !== "function") fail(`initializer must export initialize: ${entry}`);
    return initialize({ options, pluginDir, sourceRepositoryRoot, sourceDefinition,
      installerRoot: BUNDLED_REPOSITORY,
      pathsFor: (target, tool) => ({ configDir: toolConfigDir(target, tool), skillsDir: toolSkillsDir(target, tool),
        registries: [...new Set(Object.values(TOOL_DIRECTORIES).flatMap((layout) => layout.configDirs))]
          .map((directory) => join(target, directory, "cannbot-plugin.json")) }),
      install: (next) => install(next, next.pluginId === plugin.name ? initializing : [...initializing, plugin.name],
        next.pluginId === plugin.name) });
  }
  if (options.tool === "codex" && registerNative) loadCodexMarketplace();
  if (hasWorkspace(pluginDir)) {
    const configDir = toolConfigDir(options.target, options.tool);
    const registryPath = join(configDir, "cannbot-plugin.json");
    preflightWorkspaceFiles(options.target, [
      "AGENTS.md",
      ...(options.tool === "claude" ? ["CLAUDE.md"] : []),
      relative(options.target, registryPath),
    ]);
    if (existsSync(registryPath)) readJson(registryPath);
    const workspace = installWorkspace(pluginDir, options.target, options.tool);
    if (options.tool === "claude") installInstructions(pluginDir, plugin, options.target, "opencode", null);
    const instructions = installInstructions(pluginDir, plugin, options.target, options.tool, null);
    updateInstallRegistry(registryPath, {
      plugin: plugin.name,
      pluginVersion: plugin.version,
      sourcePackage: OPENCODE_PLUGIN_SPEC,
      tool: options.tool,
      skills: [],
      workspace,
      instructions: instructions ? relative(options.target, instructions) : null,
    });
    console.log(`Installed ${plugin.name}@${plugin.version} for ${options.tool}`);
    console.log(`  target: ${options.target}`);
    console.log('Next: enter the target directory and run python -m pip install -e .');
    console.log('HTTP worker only: python -m pip install -e ".[worker]"');
    return;
  }
  // TileLang retains its original agent files and workflow-relative paths.
  // Its installer resolves shared Skills without rewriting the workflow tree.
  if (plugin.name === "tilelang-op-orchestrator") {
    const args = [join(pluginDir, "init.sh"), "project", options.tool, options.target];
    if (options.skills !== undefined) args.push("--skills", options.skills);
    run("bash", args, process.cwd());
    return;
  }
  const assetRoot = resolve(options.target, ".cannbot", "plugins", plugin.name);
  if (isWithin(assetRoot, resolve(pluginDir))
      || (existsSync(assetRoot) && isWithin(realpathSync(assetRoot), realpathSync(pluginDir)))) {
    fail(`plugin source is inside its assets destination: ${pluginDir}`);
  }
  // 依赖仓库先于共享 Skills 切换完成校验：失败时不能把已安装链接指向被替换的版本。
  const preProvisioned = provisionDependencies(pluginDir, plugin, options.target, null);
  const sharedSkills = prepareSharedSkills(sourceRepositoryRoot, sourceDefinition, options.skills);
  mkdirSync(options.target, { recursive: true });
  const skillInstallMode = sourceDefinition?.skillInstallMode ?? "copy";
  const resolvedSkills = sourceDefinition
    ? resolveSourceSkills(sourceRepositoryRoot, sourceDefinition, sharedSkills?.root)
    : resolveSkills(plugin, pluginDir);
  if (options.overrideSkills) {
    const overridable = /^(repo-|workflow-cp|workflow-doc-templates$)/;
    for (const entry of readdirSync(options.overrideSkills, { withFileTypes: true })) {
      if (!entry.isDirectory()) continue;
      const skill = resolvedSkills.find((candidate) => candidate.name === entry.name);
      if (!skill || !overridable.test(entry.name)) fail(`Skill cannot be overridden: ${entry.name}`);
      const source = join(options.overrideSkills, entry.name);
      const text = readFileSync(join(source, "SKILL.md"), "utf8");
      if (text.match(/^name:\s*([^\r\n]+)$/m)?.[1]?.trim() !== entry.name) fail(`override name mismatch: ${entry.name}`);
      skill.source = source;
    }
  }
  if (options.tool === "codex" && registerNative) {
    assertCodexInputsOutsidePluginRoot(plugin, options.target, pluginDir, resolvedSkills);
  }
  const initializeBefore = definition.initializeBefore ?? [];
  if (!Array.isArray(initializeBefore)) fail("initializeBefore must be an array of plugin names");
  for (const prerequisite of initializeBefore) {
    validateInstallName(prerequisite, "initializeBefore plugin");
    if (process.env.CANNBOT_PREINITIALIZED_PLUGIN === prerequisite) continue;
    await install({ ...options, pluginId: prerequisite, pluginDir: undefined, overrideSkills: undefined,
      skills: sharedSkills?.root ?? options.skills }, [...initializing, plugin.name]);
  }
  // Prerequisite plugins can add their own catalogue entries during initialization.
  const codexMarketplace = options.tool === "codex" && registerNative ? loadCodexMarketplace() : null;
  // 依赖仓库已在共享 Skills 切换前校验通过；这里补做需要 Skill 源码的 Markdown 清理。
  applyDependencyCleaners(preProvisioned.pendingCleaners, resolvedSkills, options.target);
  const provisioned = preProvisioned.installed;
  retireInstalledSkills(definition, plugin, options.target, options.tool, resolvedSkills);
  const skillsDir = toolSkillsDir(options.target, options.tool);
  mkdirSync(skillsDir, { recursive: true });
  const installedSkills = [];
  for (const skill of resolvedSkills) {
    const destination = join(skillsDir, skill.name);
    installSkill(skill.source, destination, skillInstallMode, {
      takeoverCopied: Boolean(sourceDefinition?.takeoverCopiedSkills),
    });
    installedSkills.push(destination);
  }

  const skillRewrites = skillPathRewrites(resolvedSkills, skillsDir);
  const assets = installPluginAssets(pluginDir, plugin, options.target, sourceDefinition, skillRewrites,
    sharedSkills, definition.assets);
  const installedAgents = installAgents(pluginDir, plugin, options.tool, options.target, assets,
    undefined, skillRewrites);
  const instructions = installInstructions(pluginDir, plugin, options.target, options.tool, assets,
    skillRewrites);
  const permissionsDir = installPermissions(pluginDir, options.target);
  const runtimeSettings = installRuntimeSettings(pluginDir, options.target, options);
  const nativeHookSettings = installNativeHooks(pluginDir, options.target, options.tool, assets);
  const hookSettings = installClaudeHooks(pluginDir, options.target, options.tool, assets) ?? nativeHookSettings;
  const dependencies = provisioned.map((provision) => provision.path);
  const dependencyAssets = installDependencyAssets(provisioned, plugin, options.target, options.tool);
  const nativeSkills = [
    ...resolvedSkills,
    ...dependencyAssets.flatMap((asset) => asset.skills.map((name) => ({
      name,
      source: join(skillsDir, name),
    }))),
  ];
  const nativePlugin = !registerNative
    ? { initializer: null, discovery: relative(options.target, skillsDir) }
    : options.tool === "codex"
    ? installCodexPlugin(plugin, nativeSkills, options.target, skillInstallMode, codexMarketplace)
    : options.tool === "opencode"
      ? installOpenCodePlugin(options.target)
      : { initializer: null, discovery: `${toolConfigDir("", options.tool)}/skills` };
  const configDir = toolConfigDir(options.target, options.tool);
  mkdirSync(configDir, { recursive: true });
  const record = {
    plugin: plugin.name,
    pluginVersion: plugin.version,
    sourcePackage: OPENCODE_PLUGIN_SPEC,
    source: sourceRoot ? {
      kind: "repository",
      revisions: sourceRevisions(sourceRepositoryRoot, sharedSkills),
    } : { kind: "package", package: OPENCODE_PLUGIN_SPEC },
    tool: options.tool,
    skillInstallMode,
    skills: installedSkills.map((path) => path.slice(options.target.length + 1)),
    agents: installedAgents.map((path) => path.slice(options.target.length + 1)),
    instructions: instructions?.slice(options.target.length + 1) ?? null,
    assets: assets?.relativeRoot ?? null,
    permissions: permissionsDir?.slice(options.target.length + 1) ?? null,
    settings: runtimeSettings?.slice(options.target.length + 1) ?? null,
    hookSettings: hookSettings?.slice(options.target.length + 1) ?? null,
    dependencies,
    dependencyAssets,
    nativePlugin,
    unsupported: existsSync(join(pluginDir, "hooks")) && ["dsh", "codearts"].includes(options.tool) ? ["hooks"] : [],
  };
  record.knowledgeIndex = installKnowledgeConsumer(provisioned, options.target, options.tool,
    options.knowledgeConsumer) ? "ready" : "pending";
  updateInstallRegistry(join(configDir, "cannbot-plugin.json"), record);

  // Initializers may defer the summary so it prints after their own steps.
  if (options.summary === false) return record;
  console.log(`Installed ${plugin.name}@${plugin.version} for ${options.tool}`);
  console.log(`  skills: ${installedSkills.length}`);
  console.log(`  agents: ${installedAgents.length}`);
  console.log(`  target: ${options.target}`);
  for (const assetRecord of dependencyAssets) {
    console.log(`  dependency assets (${assetRecord.dependency}): skills=${assetRecord.skills.length} hooks=${assetRecord.hooks} agentsMd=${assetRecord.agentsMd}`);
  }
  if (record.unsupported.length) {
    console.log("  note: this client uses its native project configuration instead of Claude Code hooks");
  }
  if (options.tool === "codex" && registerNative) {
    console.log(`  codex plugin: ${plugin.name}@${nativePlugin.marketplaceName}`);
  } else if (options.tool === "opencode" && registerNative) {
    console.log(`  opencode plugin: ${nativePlugin.package}`);
  } else {
    console.log(`  ${options.tool} skills: ${nativePlugin.discovery}`);
  }
  console.log("");
  console.log("Next steps:");
  console.log(`  1. Start the client: ${LAUNCH_COMMANDS[options.tool]}`);
  const usage = USAGE_GUIDES[plugin.name];
  if (usage) {
    console.log("");
    for (const line of usage.split("\n")) {
      console.log(line ? `  ${line}` : "");
    }
  }
  if (assets && existsSync(join(assets.destinationRoot, "quickstart.md"))) {
    console.log("");
    console.log(`  Full guide: ${join(assets.destinationRoot, "quickstart.md")}`);
  }
  return record;
}

if (process.argv[1] && realpathSync(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    const options = parseArgs(process.argv.slice(2));
    if (options.command === "help") {
      printHelp(options.topic);
    } else if (options.command === "doctor") {
      const report = runDoctor({ ...options, toolDirectories: TOOL_DIRECTORIES });
      console.log(options.json ? JSON.stringify(report, null, 2) : formatDoctorReport(report));
      if (!report.ok) process.exitCode = 1;
    } else {
      await install(options);
    }
  } catch (error) {
    fail(error.message);
  }
}
