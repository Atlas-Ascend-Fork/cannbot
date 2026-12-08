// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// SPDX-License-Identifier: CANN-2.0

import {
  cpSync, existsSync, mkdtempSync, readdirSync, readFileSync, realpathSync, rmSync, writeFileSync,
} from "node:fs";
import { homedir, tmpdir } from "node:os";
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from "node:path";

function writeJson(path, value) {
  writeFileSync(path, JSON.stringify(value, null, 2) + "\n");
}

function checkInstallOutputs(pluginDir, options) {
  // The shared installer will see the temporary directory as its input.
  const outputs = [join(options.target, ".cannbot", "plugins", options.pluginId)];
  if (options.tool === "codex" && options.registerNative !== false) {
    outputs.push(resolve(process.env.HOME || homedir(), "plugins", options.pluginId));
  }
  for (const output of outputs) {
    if (!existsSync(output)) continue;
    const path = relative(realpathSync(output), realpathSync(pluginDir));
    if (path !== ".." && !path.startsWith(`..${sep}`) && !isAbsolute(path)) {
      throw new Error(`Install output contains the PyPTO plugin source: ${output}`);
    }
  }
}

function prepareSourceSkills(context, profile, tensor, directory) {
  const { skillsRepository, skillInstallMode, skills } = context.sourceDefinition;
  const selected = tensor ? [...skills] : [];
  if (tensor) {
    // Project Skill links must still resolve to the checkout after cleanup.
    const root = resolve(context.sourceRepositoryRoot, skillsRepository);
    const local = join(profile, "skills");
    for (const entry of readdirSync(local, { withFileTypes: true })) {
      const path = join(local, entry.name);
      if (entry.isDirectory() && existsSync(join(path, "SKILL.md"))) selected.push(relative(root, path));
    }
  }
  writeJson(join(directory, "plugin-sources.json"), { skillsRepository, skillInstallMode, skills: selected });
}

function copyLicenses({ pluginDir, sourceRepositoryRoot, sourceDefinition }, directory) {
  const license = join(sourceDefinition ? dirname(pluginDir) : pluginDir, "LICENSE");
  const skillsLicense = sourceDefinition
    ? resolve(sourceRepositoryRoot, sourceDefinition.skillsRepository, "LICENSE")
    : join(pluginDir, "SKILLS_LICENSE");
  for (const [source, name] of [[license, "LICENSE"], [skillsLicense, "SKILLS_LICENSE"]]) {
    if (existsSync(source)) cpSync(source, join(directory, name));
  }
}

export async function installMode(context, mode, options) {
  const { pluginDir, sourceDefinition, install } = context;
  const tensor = mode === "tensor";
  const profile = tensor ? join(pluginDir, "tensor-mode") : pluginDir;
  checkInstallOutputs(profile, options);

  const directory = mkdtempSync(join(tmpdir(), "pypto-install-mode-"));
  const cleanup = () => rmSync(directory, { recursive: true, force: true });
  process.once("exit", cleanup);
  try {
    const skip = new Set(["skills", "tensor-mode", "plugin-sources.json"].map((name) => join(profile, name)));
    cpSync(profile, directory, {
      recursive: true,
      filter: (path) => !skip.has(path) && basename(path) !== "__pycache__" && !path.endsWith(".pyc"),
    });
    if (sourceDefinition) {
      prepareSourceSkills(context, profile, tensor, directory);
    } else if (tensor) {
      const skills = join(directory, "skills");
      cpSync(join(pluginDir, "skills"), skills, { recursive: true });
      cpSync(join(profile, "skills"), skills, { recursive: true, force: false, errorOnExist: true });
    }
    if (!tensor) {
      // The npm manifest lists the package inventory. Pro gets its core Skill from plugin-install.json.
      const path = join(directory, ".claude-plugin", "plugin.json");
      const manifest = JSON.parse(readFileSync(path, "utf8"));
      delete manifest.skills;
      writeJson(path, manifest);
    }
    copyLicenses(context, directory);
    return await install({ ...options, pluginDir: directory });
  } finally {
    process.off("exit", cleanup);
    cleanup();
  }
}
