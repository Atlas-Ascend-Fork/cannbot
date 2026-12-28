// Copyright (c) 2026 CANNBot contributors
// SPDX-License-Identifier: MIT
// See script/LICENSE for the full license text.

import assert from "node:assert/strict";
import { cpSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, readlinkSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { isAbsolute, basename, delimiter, dirname, join, relative, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import test from "node:test";
import { pathToFileURL } from "node:url";
import { assemblePlugins, pluginSourceDefinition } from "../lib/plugin-bundle.js";

const packageRoot = resolve(import.meta.dirname, "..");
const repositoryRoot = resolve(packageRoot, "..");
const cli = join(packageRoot, "bin", "cannbot.js");
const installerPackage = JSON.parse(readFileSync(join(packageRoot, "package.json"), "utf8"));
const sourcePackage = `${installerPackage.name}@${installerPackage.version}`;
const tools = ["opencode", "codex", "claude", "trae", "dsh", "codearts"];
const sources = ["repository", "package"];
process.env.CANNBOT_SKIP_DEPENDENCY_REPOS = "1";
const temporarySandboxes = new Set();

test.afterEach(() => {
  for (const sandbox of temporarySandboxes) {
    rmSync(sandbox, { recursive: true, force: true });
  }
  temporarySandboxes.clear();
});

function createSandbox(prefix) {
  const sandbox = mkdtempSync(join(tmpdir(), prefix));
  temporarySandboxes.add(sandbox);
  return sandbox;
}

function createRepoSandbox(prefix) {
  const temporaryRoot = join(repositoryRoot, ".tmp");
  mkdirSync(temporaryRoot, { recursive: true });
  const sandbox = mkdtempSync(join(temporaryRoot, prefix));
  temporarySandboxes.add(sandbox);
  return sandbox;
}

test("model-train-precision-diagnose resolves its community Skill sources", () => {
  const definition = pluginSourceDefinition(repositoryRoot, "model-train-precision-diagnose");
  assert.equal(
    definition.pluginRoot,
    join(repositoryRoot, "plugins-community", "model-train-precision-diagnose"),
  );
  assert.deepEqual(definition.skills, [
    "model/model-train-precision-numerical-mismatch",
    "model/model-train-precision-nonfinite",
    "model/model-train-precision-determinism",
    "model/model-train-log-visualization",
  ]);
});

function configRoot(target, tool) {
  return join(target, tool === "codearts" ? ".codeartsdoer" : `.${tool}`);
}

function skillRoot(target, tool) {
  return tool === "codex" || tool === "opencode"
    ? join(target, ".agents", "skills")
    : join(configRoot(target, tool), "skills");
}

function assertSkillInstallation(installedSkill, source, plugin, skill, pluginRoot = "plugins") {
  const shouldLink = source === "repository";
  assert.equal(lstatSync(installedSkill).isSymbolicLink(), shouldLink);
  if (!shouldLink) return;
  assert.equal(isAbsolute(readlinkSync(installedSkill)), false);
  const definition = pluginSourceDefinition(repositoryRoot, plugin);
  assert.ok(definition, `missing source definition for ${plugin}`);
  const relativeSkill = definition.skills.find((candidate) => candidate.split("/").at(-1) === skill);
  assert.ok(relativeSkill, `missing source mapping for ${plugin}/${skill}`);
  assert.equal(
    realpathSync(installedSkill),
    realpathSync(join(repositoryRoot, definition.skillsRepository, relativeSkill)),
  );
}

function installPlugin(plugin, tool, source = "repository", env = {}) {
  const sandbox = createSandbox(`cannbot-${source}-${plugin}-${tool}-`);
  const target = join(sandbox, "project");
  mkdirSync(target);
  const args = [
    cli,
    "install",
    plugin,
    "--tool",
    tool,
    "--target",
    target,
  ];
  if (source === "repository") {
    args.push("--source", repositoryRoot, "--skills", join(repositoryRoot, "vendor", "cannbot-skills"));
  }
  const result = spawnSync(process.execPath, args, {
    cwd: target,
    encoding: "utf8",
    env: {
      ...process.env,
      HOME: join(sandbox, "home"),
      XDG_CACHE_HOME: join(sandbox, "cache"),
      CANNBOT_SKIP_CODEX_PLUGIN_ADD: "1",
      CANNBOT_SKIP_OPENCODE_PLUGIN_ADD: "1",
      ...env,
    },
  });
  assert.equal(result.status, 0, result.stderr || result.stdout);
  return { sandbox, target, result };
}

for (const source of sources) {
  for (const version of ["1.18.18", "2.1.3", "opencode v2.2.5"]) {
    test(`${source} registers the OpenCode package for ${version}`, () => {
      const sandbox = createSandbox("cannbot-opencode-registration-");
      const argsFile = join(sandbox, "args.txt");
      writeFileSync(join(sandbox, "opencode"), `#!/bin/sh
if [ "$1" = "--version" ]; then
  echo '${version}'
  exit 0
fi
if [ "$1" != "plugin" ]; then
  echo 'Unknown opencode plugin subcommand' >&2
  exit 1
fi
printf '%s\\n' "$@" > "$CANNBOT_OPENCODE_ARGS"
`, { mode: 0o755 });
      installPlugin("model-infer-optimize", "opencode", source, {
        PATH: `${sandbox}${delimiter}${process.env.PATH}`,
        CANNBOT_SKIP_OPENCODE_PLUGIN_ADD: "0",
        CANNBOT_OPENCODE_ARGS: argsFile,
      });
      assert.deepEqual(readFileSync(argsFile, "utf8").trim().split("\n"), [
        "plugin", ...(version.startsWith("1.") ? [] : ["add"]), sourcePackage,
      ]);
    });
  }
}

for (const scenario of [
  { name: "unrecognized version", version: "unknown", versionStatus: 0, registerStatus: 0, error: /cannot determine OpenCode version/, calls: ["--version"] },
  { name: "failed version probe", version: "2.2.5", versionStatus: 7, registerStatus: 0, error: /opencode --version exited with status 7/, calls: ["--version"] },
  { name: "failed registration", version: "2.2.5", versionStatus: 0, registerStatus: 9, error: /opencode exited with status 9/, calls: ["--version", `plugin add ${sourcePackage}`] },
]) {
  test(`OpenCode ${scenario.name} fails without a registration retry`, () => {
    const sandbox = createSandbox("cannbot-opencode-failure-");
    const argsFile = join(sandbox, "args.txt");
    writeFileSync(join(sandbox, "opencode"), `#!/bin/sh
printf '%s\\n' "$*" >> "$CANNBOT_OPENCODE_ARGS"
if [ "$1" = "--version" ]; then
  echo '${scenario.version}'
  exit ${scenario.versionStatus}
fi
exit ${scenario.registerStatus}
`, { mode: 0o755 });
    assert.throws(() => installPlugin("model-infer-optimize", "opencode", "repository", {
      PATH: `${sandbox}${delimiter}${process.env.PATH}`,
      CANNBOT_SKIP_OPENCODE_PLUGIN_ADD: "0",
      CANNBOT_OPENCODE_ARGS: argsFile,
    }), scenario.error);
    assert.deepEqual(readFileSync(argsFile, "utf8").trim().split("\n"), scenario.calls);
  });
}

function installWithSourceInit(plugin, tool) {
  const sandbox = createSandbox(`cannbot-init-${plugin}-${tool}-`);
  const target = join(sandbox, "project");
  mkdirSync(target);
  const sourceDefinition = pluginSourceDefinition(repositoryRoot, plugin);
  const pluginRoot = sourceDefinition?.pluginRoot ?? join(repositoryRoot, "plugins-official", plugin);
  const init = join(pluginRoot, "init.sh");
  const sourceArgs = sourceDefinition?.skills.length ? ["--skills", join(repositoryRoot, "vendor", "cannbot-skills")] : [];
  const result = spawnSync("bash", [init, "project", tool, target, ...sourceArgs], {
    cwd: pluginRoot,
    encoding: "utf8",
    env: {
      ...process.env,
      HOME: join(sandbox, "home"),
      XDG_CACHE_HOME: join(sandbox, "cache"),
      CANNBOT_SKIP_CODEX_PLUGIN_ADD: "1",
      CANNBOT_SKIP_OPENCODE_PLUGIN_ADD: "1",
      CANNBOT_SKIP_DEPENDENCY_REPOS: "1",
    },
  });
  assert.equal(result.status, 0, result.stderr || result.stdout);
  return { sandbox, target, result };
}

for (const tool of tools) {
  test(`ascendc-port-orchestrator source install exposes the renamed migration Skill for ${tool}`, () => {
    const { target } = installPlugin("ascendc-port-orchestrator", tool);
    const installed = join(skillRoot(target, tool), "ascendc-cross-gen-migration");
    assert.equal(realpathSync(installed), realpathSync(join(
      repositoryRoot, "vendor", "cannbot-skills", "ops", "ascendc-cross-gen-migration",
    )));
    assert.match(readFileSync(join(installed, "SKILL.md"), "utf8"), /^name: ascendc-cross-gen-migration$/m);
    assert.equal(existsSync(join(skillRoot(target, tool), "ascendc-cross-gen-port-light")), false);
  });
}

test("ascendc-port-orchestrator bundles the renamed migration Skill and its route assets", () => {
  const sandbox = createSandbox("cannbot-migration-bundle-");
  assemblePlugins(repositoryRoot, sandbox, ["ascendc-port-orchestrator"]);
  const plugin = join(sandbox, "plugins", "ascendc-port-orchestrator");
  const manifest = JSON.parse(readFileSync(join(plugin, ".claude-plugin", "plugin.json"), "utf8"));
  assert.ok(manifest.skills.includes("./skills/ascendc-cross-gen-migration"));
  assert.equal(manifest.skills.includes("./skills/ascendc-cross-gen-port-light"), false);
  const skill = join(plugin, "skills", "ascendc-cross-gen-migration");
  assert.match(readFileSync(join(skill, "SKILL.md"), "utf8"), /^name: ascendc-cross-gen-migration$/m);
  assert.ok(existsSync(join(skill, "routes", "2201-to-3510", "stages", "stage_0_env.md")));
});

function readPluginRecord(target, tool, plugin) {
  const registry = JSON.parse(readFileSync(join(configRoot(target, tool), "cannbot-plugin.json"), "utf8"));
  assert.equal(registry.schemaVersion, 2);
  assert.equal(Array.isArray(registry.plugins), true);
  const record = registry.plugins.find((candidate) => candidate.plugin === plugin);
  assert.ok(record, `missing install record for ${plugin}`);
  return record;
}

function assertUnifiedInstall(target, tool, plugin) {
  const root = configRoot(target, tool);
  assert.equal(existsSync(join(root, "cannbot-manifest.json")), false);
  const instructionsPath = join(target, tool === "claude" ? "CLAUDE.md" : "AGENTS.md");
  if (existsSync(instructionsPath)) {
    const instructions = readFileSync(instructionsPath, "utf8");
    const expected = plugin === "ops-direct-invoke" ? undefined : 1;
    assert.equal(instructions.match(new RegExp(`<!-- cannbot:${plugin}:start -->`, "g"))?.length, expected);
  }
}

test("repository maps every official plugin to the Skill submodule", () => {
  for (const plugin of ["ops-direct-invoke", "model-infer-optimize", "torch-compile"]) {
    const root = join(repositoryRoot, "plugins-official", plugin);
    assert.equal(existsSync(join(root, ".claude-plugin", "plugin.json")), true);
    assert.equal(existsSync(join(root, ".codex-plugin", "plugin.json")), true);
    assert.equal(existsSync(join(root, "plugin-sources.json")), true);
    if (plugin !== "ops-direct-invoke") {
      assert.equal(existsSync(join(root, "skills")), false);
    }
    const sourceDefinition = JSON.parse(readFileSync(join(root, "plugin-sources.json"), "utf8"));
    assert.equal(sourceDefinition.skillInstallMode, "symlink");
    const quickstartPath = join(root, "quickstart.md");
    if (existsSync(quickstartPath)) {
      const quickstart = readFileSync(quickstartPath, "utf8");
      assert.doesNotMatch(quickstart, /cann\.cannbot\.cn/);
      assert.doesNotMatch(quickstart, /默认安装到当前目录并使用 OpenCode/);
      assert.match(quickstart, /git clone (?:--recurse-submodules(?: --shallow-submodules)? )?https:\/\/gitcode\.com\/cann\/cannbot\.git/);
    }
    const codexManifest = JSON.parse(readFileSync(join(root, ".codex-plugin", "plugin.json"), "utf8"));
    assert.equal(codexManifest.homepage, "https://gitcode.com/cann/cannbot");
    assert.equal(codexManifest.repository, "https://gitcode.com/cann/cannbot");
    const trackedFiles = spawnSync("git", ["ls-files", "-s", "-z", `plugins-official/${plugin}`], {
      cwd: repositoryRoot,
      encoding: "utf8",
    });
    assert.equal(trackedFiles.status, 0, trackedFiles.stderr);
    for (const entry of trackedFiles.stdout.split("\0").filter((line) => line.startsWith("120000 "))) {
      const path = join(repositoryRoot, entry.slice(entry.indexOf("\t") + 1));
      assert.equal(isAbsolute(readlinkSync(path)), false);
      const destination = realpathSync(path);
      assert.ok(destination.startsWith(realpathSync(root) + "/"), `${path} must stay inside its plugin`);
    }
  }
  // ops-direct-invoke ships self-contained workflow skills in plugins-official/<id>/skills/;
  // the other plugins above resolve all skills from the submodule only.
  assert.equal(existsSync(join(repositoryRoot, "plugins-official", "ops-direct-invoke", "skills")), true);
  assert.equal(existsSync(join(repositoryRoot, "plugins-official", "model-infer-optimize", "skills")), false);
  assert.equal(existsSync(join(repositoryRoot, "vendor", "cannbot-skills", ".git")), true);
  for (const removed of ["catalog", "ops", "infra", "model", "plugins"]) {
    assert.equal(existsSync(join(repositoryRoot, removed)), false, `${removed} should not exist at repository root`);
  }
});

test("Claude marketplace matches the bundled official plugin manifests", () => {
  const marketplace = JSON.parse(readFileSync(join(repositoryRoot, ".claude-plugin", "marketplace.json"), "utf8"));
  const entries = new Map(marketplace.plugins.map((plugin) => [plugin.name, plugin]));
  const submodule = readFileSync(join(repositoryRoot, ".gitmodules"), "utf8");
  const skillSourceUrl = submodule.match(/url = (https:\/\/[^\s]+cannbot-skills[^\s]*)/)?.[1];
  assert.ok(skillSourceUrl, "missing Skill submodule URL");
  const expectedPlugins = ["catlass-op-generator", "hccl-op-generator", "model-infer-optimize", "ops-direct-invoke", "ops-direct-invoke-flash", "ops-perf-optimize", "pypto-op-orchestrator", "tilelang-op-orchestrator", "torch-compile", "triton-op-generator"];
  // Only bundled plugins have manifests; source-only workflow entries are not packaged.
  // A community plugin is bundled under its directory name, which need not match its
  // manifest name, so only official-directory entries belong to this official list;
  // community entries are validated by the dedicated loop below.
  const officialPlugins = marketplace.plugins.filter((plugin) =>
    typeof plugin.source === "string" && plugin.source.startsWith("./plugins-official/")
    && existsSync(join(packageRoot, "dist", "plugins", plugin.name)));
  for (const plugin of marketplace.plugins.filter((entry) => typeof entry.source === "string")) {
    assert.ok(existsSync(resolve(repositoryRoot, plugin.source)), plugin.source);
  }
  assert.deepEqual(officialPlugins.map((plugin) => plugin.name).sort(), expectedPlugins);
  assert.equal(entries.has("model-train-precision-diagnose"), false);
  // A community plugin is indexed by its manifest name, so its directory name may differ;
  // the manifest at the declared source path is what has to agree with the entry.
  for (const plugin of marketplace.plugins.filter(
    (entry) => typeof entry.source === "string" && entry.source.startsWith("./plugins-community/"),
  )) {
    const manifest = JSON.parse(readFileSync(
      join(repositoryRoot, plugin.source, ".claude-plugin", "plugin.json"),
      "utf8",
    ));
    assert.equal(manifest.name, plugin.name);
    assert.equal(plugin.version, manifest.version);
  }
  assert.equal(marketplace.owner.url, "https://gitcode.com/cann/cannbot");
  for (const plugin of officialPlugins) {
    assert.equal(plugin.source, `./plugins-official/${plugin.name}`);
    const manifest = JSON.parse(readFileSync(
      join(repositoryRoot, "plugins-official", plugin.name, ".claude-plugin", "plugin.json"),
      "utf8",
    ));
    assert.equal(plugin.version, manifest.version);
    assert.equal(plugin.description, manifest.description);
    assert.deepEqual(plugin.dependencies, manifest.dependencies);
    assert.equal(manifest.homepage, "https://gitcode.com/cann/cannbot");
    assert.equal(manifest.repository, "https://gitcode.com/cann/cannbot");
    for (const path of manifest.skills ?? []) assert.ok(existsSync(join(repositoryRoot, plugin.source, path, "SKILL.md")), path);

    const sourceDefinition = JSON.parse(readFileSync(
      join(repositoryRoot, "plugins-official", plugin.name, "plugin-sources.json"),
      "utf8",
    ));
    const marketplaceSkills = (manifest.dependencies ?? []).flatMap((dependency) => {
      const entry = entries.get(dependency);
      assert.equal(entry.category, "skills");
      assert.equal(entry.strict, false);
      assert.equal(entry.source.source, "git-subdir");
      assert.equal(entry.source.url, skillSourceUrl);
      assert.match(entry.source.sha, /^[0-9a-f]{40}$/);
      return entry.skills.map((skill) => `${entry.source.path}/${skill.replace(/^\.\//, "")}`);
    });
    if (manifest.dependencies) {
      assert.deepEqual(marketplaceSkills.sort(), sourceDefinition.skills.sort());
    } else {
      for (const skill of sourceDefinition.skills) {
        assert.ok(existsSync(join(repositoryRoot, sourceDefinition.skillsRepository, skill, 'SKILL.md')), skill);
      }
    }

    const bundledManifest = JSON.parse(readFileSync(
      join(packageRoot, "dist", "plugins", plugin.name, ".claude-plugin", "plugin.json"),
      "utf8",
    ));
    assert.equal(bundledManifest.dependencies, undefined);
    // The bundled manifest lists the union of submodule skills (plugin-sources.json)
    // and any self-contained skills shipped inside the plugin (plugins-official/<id>/skills/).
    const bundledSkills = bundledManifest.skills.map((skill) => skill.replace(/^\.\/skills\//, "")).sort();
    const submoduleSkills = sourceDefinition.skills.map((skill) => skill.split("/").at(-1)).sort();
    const selfContainedSkills = [];
    const selfContainedRoot = join(repositoryRoot, "plugins-official", plugin.name, "skills");
    if (existsSync(selfContainedRoot)) {
      for (const entry of readdirSync(selfContainedRoot)) {
        if (existsSync(join(selfContainedRoot, entry, "SKILL.md"))) selfContainedSkills.push(entry);
      }
    }
    assert.deepEqual(bundledSkills, [...submoduleSkills, ...selfContainedSkills].sort());
  }
});

test("Claude marketplace Skill entries exist at their pinned commits", () => {
  const marketplace = JSON.parse(readFileSync(join(repositoryRoot, ".claude-plugin", "marketplace.json"), "utf8"));
  const submodule = readFileSync(join(repositoryRoot, ".gitmodules"), "utf8");
  const skillSourceUrl = submodule.match(/url = (https:\/\/[^\s]+cannbot-skills[^\s]*)/)?.[1];
  assert.ok(skillSourceUrl, "missing Skill submodule URL");
  const skillsRepository = join(repositoryRoot, "vendor", "cannbot-skills");
  for (const plugin of marketplace.plugins) {
    const source = plugin.source;
    if (typeof source !== "object" || source === null || source.source !== "git-subdir") continue;
    assert.equal(source.url, skillSourceUrl, plugin.name);
    assert.match(source.sha, /^[0-9a-f]{40}$/, plugin.name);
    assert.ok(Array.isArray(plugin.skills) && plugin.skills.length > 0, plugin.name);
    for (const skill of plugin.skills) {
      const relativeSkill = skill.replace(/^\.\//, "");
      const skillPath = `${source.path}/${relativeSkill}/SKILL.md`;
      const result = spawnSync("git", ["-C", skillsRepository, "cat-file", "-e", `${source.sha}:${skillPath}`], {
        encoding: "utf8",
      });
      assert.equal(result.status, 0, `${plugin.name}: ${skillPath} missing at ${source.sha}`);
    }
  }
});

test("package bundle includes plugin licenses", () => {
  assert.equal(
    readFileSync(join(packageRoot, "dist", "plugins", "LICENSE"), "utf8"),
    readFileSync(join(repositoryRoot, "plugins-official", "LICENSE"), "utf8"),
  );
  for (const plugin of ["model-infer-optimize", "ops-direct-invoke", "ops-perf-optimize", "triton-op-generator"]) {
    assert.equal(
      readFileSync(join(packageRoot, "dist", "plugins", plugin, "LICENSE"), "utf8"),
      readFileSync(join(repositoryRoot, "plugins-official", "LICENSE"), "utf8"),
    );
    const source = JSON.parse(readFileSync(
      join(repositoryRoot, "plugins-official", plugin, "plugin-sources.json"), "utf8"));
    assert.equal(
      readFileSync(join(packageRoot, "dist", "plugins", plugin, "SKILLS_LICENSE"), "utf8"),
      readFileSync(join(repositoryRoot, source.skillsRepository, "LICENSE"), "utf8"),
    );
  }
  assert.equal(
    readFileSync(join(packageRoot, "dist", "plugins", "model-train-precision-diagnose", "LICENSE"), "utf8"),
    readFileSync(join(repositoryRoot, "plugins-community", "model-train-precision-diagnose", "LICENSE"), "utf8"),
  );
  assert.equal(
    readFileSync(join(packageRoot, "dist", "plugins", "model-train-precision-diagnose", "SKILLS_LICENSE"), "utf8"),
    readFileSync(join(repositoryRoot, "vendor", "cannbot-skills", "LICENSE"), "utf8"),
  );
});

for (const source of sources) {
  for (const tool of tools) {
    test(`${source} installs model-infer-optimize for ${tool}`, () => {
      const { target } = installPlugin("model-infer-optimize", tool, source);
      const root = configRoot(target, tool);
      const agent = tool === "codex" ? "model-infer-analyzer.toml" : "model-infer-analyzer.md";
      const workflow = join(target, ".cannbot", "plugins", "model-infer-optimize", "workflows");
      assert.equal(existsSync(join(skillRoot(target, tool), "model-infer-migrator", "SKILL.md")), true);
      assert.equal(existsSync(join(root, "agents", agent)), true);
      assert.equal(existsSync(join(workflow, "optimize-workflow.md")), true);
      const record = readPluginRecord(target, tool, "model-infer-optimize");
      assert.equal(record.skills.length, 13);
      assert.equal(existsSync(join(skillRoot(target, tool), "model-infer-superkernel")), false);
      assert.equal(record.agents.length, 9);
      assert.equal(record.sourcePackage, sourcePackage);
      assert.equal(record.source.kind, source);
      assert.equal(record.skillInstallMode, source === "repository" ? "symlink" : "copy");
      assertSkillInstallation(
        join(skillRoot(target, tool), "model-infer-migrator"),
        source,
        "model-infer-optimize",
        "model-infer-migrator",
      );
      assertUnifiedInstall(target, tool, "model-infer-optimize");
      if (tool === "claude") {
        assert.equal(existsSync(join(root, "settings.json")), true);
        assert.equal(existsSync(join(target, ".cannbot", "plugins", "model-infer-optimize", "hooks", "pre_tool_use.py")), true);
      }
      if (tool === "codex" || tool === "claude") {
        const hooksPath = join(root, tool === "codex" ? "hooks.json" : "settings.json");
        const hooks = JSON.parse(readFileSync(hooksPath, "utf8")).hooks;
        assert.equal(hooks.PostToolUse[0].matcher, "Read|Edit|Write");
        assert.equal(hooks.SubagentStop[0].matcher, "model-infer-implementer");
      }
    });
  }
}

const trainPrecisionSkills = [
  "model-train-precision-numerical-mismatch",
  "model-train-precision-nonfinite",
  "model-train-precision-determinism",
  "model-train-log-visualization",
];
const trainPrecisionAgents = [
  "model-train-precision-scope-reducer-agent",
  "model-train-precision-numerical-mismatch-agent",
  "model-train-precision-nonfinite-agent",
  "model-train-precision-determinism-agent",
  "model-train-precision-reviewer-agent",
];
const trainPrecisionReferences = [
  "cluster-execution-and-artifact-plane.md",
  "dump-integrity-and-compare-gate.md",
  "evidence-and-risk-policy.md",
  "intake-routing.md",
  "optional-hardware-and-silent-error-checks.md",
  "preflight-checklist.md",
  "record-templates.md",
  "reviewer-contract.md",
  "scope-reduction.md",
  "subagent-prompt-templates.md",
  "tool-semantics-and-version-probe.md",
];

for (const source of sources) {
  for (const tool of tools) {
    test(`${source} installs model-train-precision-diagnose for ${tool}`, () => {
      const plugin = "model-train-precision-diagnose";
      const { target } = installPlugin(plugin, tool, source);
      const root = configRoot(target, tool);
      const agentExtension = tool === "codex" ? ".toml" : ".md";
      const workflowRoot = join(target, ".cannbot", "plugins", plugin, "workflows");
      const installedReferencePrefix = `.cannbot/plugins/${plugin}/workflows/references/`;

      for (const skill of trainPrecisionSkills) {
        const installedSkill = join(skillRoot(target, tool), skill);
        assert.equal(existsSync(join(installedSkill, "SKILL.md")), true);
        assertSkillInstallation(installedSkill, source, plugin, skill);
      }
      for (const agent of trainPrecisionAgents) {
        const installedAgent = join(root, "agents", `${agent}${agentExtension}`);
        assert.equal(existsSync(installedAgent), true);
        const content = readFileSync(installedAgent, "utf8");
        assert.equal(content.includes(installedReferencePrefix), true);
        assert.doesNotMatch(content, /\.\.\/(?:\.cannbot|references|workflows)\//);
      }

      assert.equal(existsSync(join(workflowRoot, "precision-diagnose-workflow.md")), true);
      for (const reference of trainPrecisionReferences) {
        assert.equal(existsSync(join(workflowRoot, "references", reference)), true);
      }

      const instructionsPath = join(target, tool === "claude" ? "CLAUDE.md" : "AGENTS.md");
      const instructions = readFileSync(instructionsPath, "utf8");
      assert.equal(instructions.includes(installedReferencePrefix), true);
      assert.doesNotMatch(instructions, /\.\.\/(?:\.cannbot|references|workflows)\//);

      const record = readPluginRecord(target, tool, plugin);
      assert.equal(record.skills.length, 4);
      assert.equal(record.agents.length, 5);
      assert.equal(record.source.kind, source);
      assert.equal(record.skillInstallMode, source === "repository" ? "symlink" : "copy");
      assertUnifiedInstall(target, tool, plugin);
    });
  }
}

for (const source of sources) {
  test(`${source} installs ops-perf-optimize workflow tools`, () => {
    const { target, result: installResult } = installPlugin("ops-perf-optimize", "opencode", source,
      { CANNBOT_SKIP_OPMODEL_INSTALL: "1" });
    // Query is installed by the knowledge repository's consumer installer,
    // preserving its Contract dependencies and prepared index.
    assert.equal(existsSync(join(skillRoot(target, "opencode"), "knowledge-query")), false);
    const installedSkills = skillRoot(target, "opencode");
    for (const [skill, reference] of [
      ["ascendc-code-review", "workflows/file-review.md"],
      ["ascendc-api-best-practices", "SKILL.md"],
      ["gitcode-toolkit", "scripts/preflight.sh"],
      ["cannbot-dsl-code-reviewer", "steps/report-write.md"],
      ["cann-error-code-standard", "references/documented-error-codes.json"],
    ]) {
      assertSkillInstallation(join(installedSkills, skill), source, "ops-perf-optimize", skill);
      assert.ok(existsSync(join(installedSkills, skill, "SKILL.md")), skill);
      assert.ok(existsSync(join(installedSkills, skill, reference)), reference);
    }
    assert.ok(existsSync(join(skillRoot(target, "opencode"), "ops-profiling-report", "profilers.json")));
    const pluginRoot = join(target, ".cannbot", "plugins", "ops-perf-optimize");
    const workflowRoot = join(skillRoot(target, "opencode"), "ops-perf-optimize-workflow");
    const workflowScripts = join(workflowRoot, "scripts");
    for (const script of ["workflow_state.py", "prepare_case_sets.py", "validate_source_isolation.py"]) {
      assert.equal(existsSync(join(workflowScripts, script)), true, script);
    }
    assert.equal(existsSync(join(workflowRoot, "workflows", "task-prompts.md")), true);
    assert.equal(existsSync(join(workflowRoot, "workflows", "prompts", "baseline.md")), true);
    assert.equal(existsSync(join(pluginRoot, "workflows")), false);
    assert.equal(existsSync(join(pluginRoot, "scripts")), false);
    assert.equal(existsSync(join(pluginRoot, "quickstart.md")), true);
    assert.match(installResult.stdout, /方式一：自动化调优/);
    assert.match(installResult.stdout, /方式二：交互式调优/);
    const agentFile = join(target, ".opencode", "agents", "perf-optimize.md");
    assert.equal(existsSync(agentFile), true);
    assert.match(readFileSync(agentFile, "utf8"), /^name: perf-optimize$/m);
    assert.deepEqual(readPluginRecord(target, "opencode", "ops-perf-optimize").agents,
      [".opencode/agents/perf-optimize.md"]);
  });
}

for (const plugin of ["model-infer-optimize"]) {
  test(`${plugin} source init delegates to the unified installer`, () => {
    const { target } = installWithSourceInit(plugin, "opencode");
    const record = readPluginRecord(target, "opencode", plugin);
    assert.equal(record.skillInstallMode, "symlink");
    assert.equal(lstatSync(join(target, record.skills[0])).isSymbolicLink(), true);
    assert.equal(existsSync(join(configRoot(target, "opencode"), "cannbot-plugin.json")), true);
    assertUnifiedInstall(target, "opencode", plugin);
  });
}

test("model-train-precision-diagnose source init delegates to the unified installer", () => {
  const plugin = "model-train-precision-diagnose";
  const { target } = installWithSourceInit(plugin, "opencode");
  const record = readPluginRecord(target, "opencode", plugin);
  assert.equal(record.skillInstallMode, "symlink");
  assert.equal(record.skills.length, 4);
  assert.equal(record.agents.length, 5);
  assert.equal(
    existsSync(join(target, ".cannbot", "plugins", plugin, "workflows", "references", "tool-semantics-and-version-probe.md")),
    true,
  );
  assertUnifiedInstall(target, "opencode", plugin);
});

test("source init defaults to the source repository root and reads the manifest name", () => {
  const sandbox = createSandbox("cannbot-init-default-");
  const fixtureRepository = join(sandbox, "repository");
  const pluginDir = join(fixtureRepository, "plugins-official", "fixture-plugin");
  const fixtureCli = join(fixtureRepository, "script", "bin", "cannbot.js");
  const capture = join(sandbox, "args.json");
  mkdirSync(join(pluginDir, ".claude-plugin"), { recursive: true });
  writeFileSync(join(pluginDir, ".claude-plugin", "plugin.json"), JSON.stringify({ name: "fixture-entry" }));
  mkdirSync(join(fixtureRepository, "script", "bin"), { recursive: true });
  writeFileSync(fixtureCli, [
    "const fs = require('node:fs');",
    "fs.writeFileSync(process.env.CANNBOT_CAPTURE, JSON.stringify(process.argv.slice(2)));",
    "",
  ].join("\n"));

  const result = spawnSync("bash", [join(packageRoot, "bin", "source-plugin-init.sh"), pluginDir], {
    cwd: pluginDir,
    encoding: "utf8",
    env: { ...process.env, CANNBOT_CAPTURE: capture },
  });
  assert.equal(result.status, 0, result.stderr || result.stdout);
  const args = JSON.parse(readFileSync(capture, "utf8"));
  assert.deepEqual(args, [
    "install",
    "fixture-entry",
    "--tool",
    "opencode",
    "--target",
    fixtureRepository,
    "--source",
    fixtureRepository,
    "--plugin-dir",
    pluginDir,
  ]);

  const skills = "a25ecb1cda6234d9a95493bf8c913f81b86b55a0";
  const withSkills = spawnSync("bash", [
    join(packageRoot, "bin", "source-plugin-init.sh"), pluginDir, "codex", join(sandbox, "target"), "--skills", skills,
  ], {
    cwd: pluginDir,
    encoding: "utf8",
    env: { ...process.env, CANNBOT_CAPTURE: capture },
  });
  assert.equal(withSkills.status, 0, withSkills.stderr || withSkills.stdout);
  assert.deepEqual(JSON.parse(readFileSync(capture, "utf8")), [
    "install",
    "fixture-entry",
    "--tool",
    "codex",
    "--target",
    join(sandbox, "target"),
    "--source",
    fixtureRepository,
    "--plugin-dir",
    pluginDir,
    "--skills",
    skills,
  ]);
});

test("source install links a selected local shared Skill repository and records its revision", () => {
  const sandbox = createSandbox("cannbot-local-skills-");
  const target = join(sandbox, "project");
  const skills = join(sandbox, "cannbot-skills");
  mkdirSync(target);
  const definition = pluginSourceDefinition(repositoryRoot, "model-infer-optimize");
  for (const skill of definition.skills) {
    mkdirSync(join(skills, skill), { recursive: true });
    writeFileSync(join(skills, skill, "SKILL.md"), [
      "---",
      `name: ${skill.split("/").at(-1)}`,
      "description: fixture",
      "---",
      "",
    ].join("\n"));
  }
  writeFileSync(join(skills, "LICENSE"), "fixture shared license\n");
  for (const args of [["init"], ["add", "."], ["-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "fixture"]]) {
    const result = spawnSync("git", args, { cwd: skills, encoding: "utf8" });
    assert.equal(result.status, 0, result.stderr || result.stdout);
  }

  const result = spawnSync(process.execPath, [
    cli, "install", "model-infer-optimize", "--tool", "codex", "--target", target,
    "--source", repositoryRoot, "--skills", skills,
  ], {
    cwd: target,
    encoding: "utf8",
    env: {
      ...process.env,
      HOME: join(sandbox, "home"),
      XDG_CACHE_HOME: join(sandbox, "cache"),
      CANNBOT_SKIP_CODEX_PLUGIN_ADD: "1",
      CANNBOT_SKIP_DEPENDENCY_REPOS: "1",
    },
  });
  assert.equal(result.status, 0, result.stderr || result.stdout);
  const record = readPluginRecord(target, "codex", "model-infer-optimize");
  assert.equal(record.source.revisions["cannbot-skills"].selection, "local-path");
  assert.equal(record.source.revisions["cannbot-skills"].path, skills);
  assert.equal(record.source.revisions["cannbot-skills"].commit, spawnSync(
    "git", ["-C", skills, "rev-parse", "HEAD"], { encoding: "utf8" },
  ).stdout.trim());
  assert.equal(realpathSync(join(skillRoot(target, "codex"), "model-infer-fusion")),
    realpathSync(join(skills, "model", "model-infer-fusion")));
  assert.equal(readFileSync(join(target, ".cannbot", "plugins", "model-infer-optimize", "SKILLS_LICENSE"), "utf8"),
    "fixture shared license\n");
});

test("source install preserves an existing real Skill directory", () => {
  const sandbox = createSandbox("cannbot-skill-collision-");
  const target = join(sandbox, "project");
  const destination = join(target, ".agents", "skills", "model-infer-fusion");
  const sentinel = join(destination, "user-content.txt");
  mkdirSync(destination, { recursive: true });
  writeFileSync(sentinel, "keep\n");

  const result = spawnSync(process.execPath, [
    cli,
    "install",
    "model-infer-optimize",
    "--tool",
    "opencode",
    "--target",
    target,
    "--source",
    repositoryRoot,
    "--skills",
    join(repositoryRoot, "vendor", "cannbot-skills"),
  ], {
    cwd: target,
    encoding: "utf8",
    env: {
      ...process.env,
      HOME: join(sandbox, "home"),
      CANNBOT_SKIP_OPENCODE_PLUGIN_ADD: "1",
      CANNBOT_SKIP_DEPENDENCY_REPOS: "1",
    },
  });
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /Skill destination already exists and is not a symlink/);
  assert.equal(readFileSync(sentinel, "utf8"), "keep\n");
  assert.equal(lstatSync(destination).isDirectory(), true);
});

test("source install rejects plugin and Skill names that escape their install roots", () => {
  const sandbox = createRepoSandbox("cannbot-unsafe-install-name-");
  const sourceRoot = join(sandbox, "source");
  const pluginRoot = join(sourceRoot, "plugins-official", "fixture-directory");
  const skillSource = join(pluginRoot, "skills", "fixture-skill");
  const victim = join(sandbox, "victim");
  const sentinel = join(victim, "sentinel.txt");
  mkdirSync(join(pluginRoot, ".claude-plugin"), { recursive: true });
  mkdirSync(skillSource, { recursive: true });
  mkdirSync(victim, { recursive: true });
  writeFileSync(sentinel, "preserve this file\n");

  const runInstall = (pluginId, target) => spawnSync(process.execPath, [
    cli,
    "install",
    pluginId,
    "--tool",
    "dsh",
    "--target",
    target,
    "--source",
    sourceRoot,
    "--plugin-dir",
    pluginRoot,
  ], {
    cwd: repositoryRoot,
    encoding: "utf8",
    env: {
      ...process.env,
      HOME: join(sandbox, "home"),
      CANNBOT_SKIP_DEPENDENCY_REPOS: "1",
    },
  });

  writeFileSync(join(pluginRoot, ".claude-plugin", "plugin.json"), JSON.stringify({
    name: "../../../victim",
    version: "1.0.0",
    description: "fixture plugin",
  }));
  writeFileSync(join(skillSource, "SKILL.md"), "---\nname: safe-skill\ndescription: fixture\n---\n");
  const unsafePlugin = runInstall("fixture-plugin", join(sandbox, "plugin-target"));
  assert.notEqual(unsafePlugin.status, 0);
  assert.match(unsafePlugin.stderr, /plugin manifest name must be a path-safe identifier/);
  assert.equal(readFileSync(sentinel, "utf8"), "preserve this file\n");

  writeFileSync(join(pluginRoot, ".claude-plugin", "plugin.json"), JSON.stringify({
    name: "fixture-plugin",
    version: "1.0.0",
    description: "fixture plugin",
  }));
  writeFileSync(join(skillSource, "SKILL.md"), "---\nname: ../../../victim\ndescription: fixture\n---\n");
  const unsafeSkill = runInstall("fixture-plugin", join(sandbox, "skill-target"));
  assert.notEqual(unsafeSkill.status, 0);
  assert.match(unsafeSkill.stderr, /Skill name must be a path-safe identifier/);
  assert.equal(readFileSync(sentinel, "utf8"), "preserve this file\n");

  const unsafeId = runInstall("../../../victim", join(sandbox, "plugin-id-target"));
  assert.notEqual(unsafeId.status, 0);
  assert.match(unsafeId.stderr, /plugin id must be a path-safe identifier/);
  assert.equal(readFileSync(sentinel, "utf8"), "preserve this file\n");

  writeFileSync(join(skillSource, "SKILL.md"), "---\nname: safe-skill\ndescription: fixture\n---\n");
  const safeTarget = join(sandbox, "safe-target");
  const safeInstall = runInstall("fixture-plugin", safeTarget);
  assert.equal(safeInstall.status, 0, safeInstall.stderr || safeInstall.stdout);
  assert.equal(readFileSync(sentinel, "utf8"), "preserve this file\n");
  assert.equal(existsSync(join(safeTarget, ".dsh", "skills", "safe-skill", "SKILL.md")), true);
});

test("reinstall preserves user instructions and keeps one managed block", () => {
  const { sandbox, target } = installPlugin("model-infer-optimize", "dsh", "package");
  const instructionsPath = join(target, "AGENTS.md");
  writeFileSync(instructionsPath, `user instructions\n\n${readFileSync(instructionsPath, "utf8")}`);
  const result = spawnSync(process.execPath, [
    cli,
    "install",
    "model-infer-optimize",
    "--tool",
    "dsh",
    "--target",
    target,
  ], {
    cwd: target,
    encoding: "utf8",
    env: {
      ...process.env,
      HOME: join(sandbox, "home"),
      XDG_CACHE_HOME: join(sandbox, "cache"),
      CANNBOT_SKIP_DEPENDENCY_REPOS: "1",
    },
  });
  assert.equal(result.status, 0, result.stderr || result.stdout);
  const instructions = readFileSync(instructionsPath, "utf8");
  assert.match(instructions, /^user instructions/m);
  assert.equal(instructions.match(/<!-- cannbot:model-infer-optimize:start -->/g)?.length, 1);
});

test("Claude hook installation is idempotent", () => {
  const first = installPlugin("model-infer-optimize", "claude", "package");
  const settingsPath = join(first.target, ".claude", "settings.json");
  const before = readFileSync(settingsPath, "utf8");
  const result = spawnSync(process.execPath, [
    cli,
    "install",
    "model-infer-optimize",
    "--tool",
    "claude",
    "--target",
    first.target,
  ], {
    cwd: first.target,
    encoding: "utf8",
    env: {
      ...process.env,
      HOME: join(first.sandbox, "home"),
      XDG_CACHE_HOME: join(first.sandbox, "cache"),
      CANNBOT_SKIP_DEPENDENCY_REPOS: "1",
    },
  });
  assert.equal(result.status, 0, result.stderr || result.stdout);
  assert.equal(readFileSync(settingsPath, "utf8"), before);
});

for (const tool of ["claude", "codex"]) {
  test(`${tool} upgrades model inference hooks and retires only recorded Skills`, () => {
    const { sandbox, target } = installPlugin("model-infer-optimize", tool, "package");
    const config = configRoot(target, tool);
    const hookPath = join(config, tool === "codex" ? "hooks.json" : "settings.json");
    const settings = JSON.parse(readFileSync(hookPath, "utf8"));
    const handler = settings.hooks.PostToolUse[0].hooks[0];
    const userHook = { type: "command", command: "echo user-hook" };
    settings.hooks.PostToolUse = [{ matcher: "Read", hooks: [handler, userHook] }];
    settings.userPreference = "keep";
    writeFileSync(hookPath, JSON.stringify(settings));
    const retired = join(skillRoot(target, tool), "model-infer-superkernel");
    mkdirSync(retired);
    writeFileSync(join(retired, "local-edit.md"), "user edits");
    const registryPath = join(config, "cannbot-plugin.json");
    const registry = JSON.parse(readFileSync(registryPath, "utf8"));
    registry.plugins.find((item) => item.plugin === "model-infer-optimize")
      .skills.push(retired.slice(target.length + 1));
    writeFileSync(registryPath, JSON.stringify(registry));
    const reinstall = () => {
      const result = spawnSync(process.execPath, [cli, "install", "model-infer-optimize",
        "--tool", tool, "--target", target], { encoding: "utf8", env: {
        ...process.env, HOME: join(sandbox, "home"), XDG_CACHE_HOME: join(sandbox, "cache"),
        CANNBOT_SKIP_CODEX_PLUGIN_ADD: "1", CANNBOT_SKIP_DEPENDENCY_REPOS: "1",
      } });
      assert.equal(result.status, 0, result.stderr || result.stdout);
    };
    reinstall();
    const upgraded = JSON.parse(readFileSync(hookPath, "utf8"));
    assert.equal(upgraded.userPreference, "keep");
    assert.deepEqual(upgraded.hooks.PostToolUse.map((group) => group.matcher), ["Read", "Read|Edit|Write"]);
    assert.deepEqual(upgraded.hooks.PostToolUse[0].hooks, [userHook]);
    assert.equal(existsSync(retired), false);
    const backups = join(target, ".cannbot", "retired-skills", "model-infer-optimize", tool);
    const [backup] = readdirSync(backups);
    assert.equal(readFileSync(join(backups, backup, "local-edit.md"), "utf8"), "user edits");
    mkdirSync(retired);
    writeFileSync(join(retired, "SKILL.md"), "manual skill");
    reinstall();
    assert.equal(readFileSync(join(retired, "SKILL.md"), "utf8"), "manual skill");
    assert.deepEqual(JSON.parse(readFileSync(hookPath, "utf8")), upgraded);
    assert.equal(readdirSync(backups).length, 1);
  });
}

test("declarative dependencies use the same project-level install flow", () => {
  const sandbox = createSandbox("cannbot-dependency-");
  const dependencyRepository = join(sandbox, "dependency-repository");
  mkdirSync(dependencyRepository);
  const initialized = spawnSync("git", ["init", "--quiet", dependencyRepository], { encoding: "utf8" });
  assert.equal(initialized.status, 0, initialized.stderr || initialized.stdout);

  const plugin = "dependency-fixture";
  const bundleRoot = join(sandbox, "bundle");
  const pluginRoot = join(bundleRoot, "plugins-official", plugin);
  const skillsRepository = join(bundleRoot, "skills-repository");
  const fixtureSkill = join(skillsRepository, "fixture-skill");
  mkdirSync(join(pluginRoot, ".claude-plugin"), { recursive: true });
  mkdirSync(join(fixtureSkill, "scripts"), { recursive: true });
  mkdirSync(join(skillsRepository, ".git"));
  writeFileSync(join(pluginRoot, ".claude-plugin", "plugin.json"), JSON.stringify({
    name: plugin,
    version: "1.0.0",
    description: "Dependency fixture",
  }));
  writeFileSync(join(pluginRoot, "plugin-sources.json"), JSON.stringify({
    skillsRepository: "skills-repository",
    skillInstallMode: "symlink",
    skills: ["fixture-skill"],
  }));
  writeFileSync(join(fixtureSkill, "SKILL.md"), [
    "---",
    "name: fixture-skill",
    "description: Test fixture",
    "---",
    "",
  ].join("\n"));
  writeFileSync(join(fixtureSkill, "scripts", "clean_markdown.py"), [
    "import argparse",
    "from pathlib import Path",
    "parser = argparse.ArgumentParser()",
    "parser.add_argument('--dir', required=True)",
    "parser.add_argument('--no-backup', action='store_true')",
    "parser.add_argument('--quiet', action='store_true')",
    "args = parser.parse_args()",
    "Path(args.dir, '.cleaned-by-skill').write_text('cleaned\\n')",
    "",
  ].join("\n"));
  writeFileSync(join(pluginRoot, "plugin-install.json"), JSON.stringify({
    dependencies: [{
      name: "fixture-dependency",
      repository: dependencyRepository,
      expose: "fixture-dependency",
      cleanMarkdownWithSkill: "fixture-skill",
    }],
  }));

  const target = join(sandbox, "project");
  mkdirSync(target);
  const result = spawnSync(process.execPath, [
    cli,
    "install",
    plugin,
    "--tool",
    "dsh",
    "--target",
    target,
    "--source",
    bundleRoot,
  ], {
    cwd: target,
    encoding: "utf8",
    env: {
      ...process.env,
      HOME: join(sandbox, "home"),
      XDG_CACHE_HOME: join(sandbox, "cache"),
      CANNBOT_SKIP_DEPENDENCY_REPOS: "0",
    },
  });
  assert.equal(result.status, 0, result.stderr || result.stdout);
  const checkout = join(target, ".cannbot", "dependencies", plugin, "fixture-dependency");
  assert.equal(existsSync(join(checkout, ".git")), true);
  assert.equal(readFileSync(join(checkout, ".cleaned-by-skill"), "utf8"), "cleaned\n");
  assert.equal(lstatSync(join(target, "fixture-dependency")).isSymbolicLink(), true);
  assert.equal(isAbsolute(readlinkSync(join(target, "fixture-dependency"))), false);
  const record = readPluginRecord(target, "dsh", plugin);
  assert.deepEqual(record.dependencies, [join(".cannbot", "dependencies", plugin, "fixture-dependency")]);
});

// Dependency repository assets: a plugin without a local skills/ directory declares
// an "assets" dependency; the installer clones the dependency repository, reads the
// plugin-assets.json manifest inside it (inline keys in plugin-install.json override),
// and links the declared Skills / hooks / AGENTS.md into the target project.
function createDependencyRepository(sandbox, name, files) {
  const repository = join(sandbox, name);
  for (const [relativePath, content] of Object.entries(files)) {
    const path = join(repository, relativePath);
    mkdirSync(dirname(path), { recursive: true });
    writeFileSync(path, content);
  }
  for (const args of [
    ["init", "--quiet"],
    ["add", "-A"],
    ["-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "--quiet", "-m", "fixture"],
  ]) {
    const result = spawnSync("git", args, { cwd: repository, encoding: "utf8" });
    assert.equal(result.status, 0, result.stderr || result.stdout);
  }
  return repository;
}

function createAssetsPluginBundle(sandbox, dependencies) {
  const bundleRoot = join(sandbox, "bundle");
  const pluginRoot = join(bundleRoot, "plugins-official", "asset-fixture");
  mkdirSync(join(pluginRoot, ".claude-plugin"), { recursive: true });
  writeFileSync(join(pluginRoot, ".claude-plugin", "plugin.json"), JSON.stringify({
    name: "asset-fixture",
    version: "1.0.0",
    description: "Dependency assets fixture",
  }));
  writeFileSync(join(pluginRoot, "plugin-install.json"), JSON.stringify({ dependencies }));
  return bundleRoot;
}

function installAssetsFixture(bundleRoot, target, sandbox, tool) {
  mkdirSync(target, { recursive: true });
  const result = spawnSync(process.execPath, [
    cli, "install", "asset-fixture", "--tool", tool, "--target", target, "--source", bundleRoot,
  ], {
    cwd: target,
    encoding: "utf8",
    env: {
      ...process.env,
      HOME: join(sandbox, "home"),
      XDG_CACHE_HOME: join(sandbox, "cache"),
      CANNBOT_SKIP_CODEX_PLUGIN_ADD: "1",
      CANNBOT_SKIP_OPENCODE_PLUGIN_ADD: "1",
      CANNBOT_SKIP_DEPENDENCY_REPOS: "0",
    },
  });
  return result;
}

const manifestSkillFiles = {
  "ops/demo-skill/SKILL.md": ["---", "name: demo-skill", "description: Fixture", "---", ""].join("\n"),
  "plugins-official/demo-plugin/plugin-assets.json": JSON.stringify({
    plugin: "demo-plugin",
    skills: { dir: "ops", names: ["demo-skill"] },
    hooks: { dir: "plugins-official/demo-plugin/hooks" },
    agentsMd: "plugins-official/demo-plugin/AGENTS.md",
  }),
  "plugins-official/demo-plugin/hooks/hooks.json": JSON.stringify({
    hooks: {
      SessionStart: [{
        matcher: "",
        hooks: [{ type: "command", command: "node ${CLAUDE_PLUGIN_ROOT}/hooks/session-start.js" }],
      }],
    },
  }),
  "plugins-official/demo-plugin/AGENTS.md": "# Demo Plugin\n\nRun `bash skills/demo-skill/scripts/check.sh`.\n",
};

test("dependency assets install Skills, hooks and instructions from the dependency repository", () => {
  const sandbox = createSandbox("cannbot-dep-assets-");
  const dependency = createDependencyRepository(sandbox, "skills-repository", manifestSkillFiles);
  const bundleRoot = createAssetsPluginBundle(sandbox, [{
    name: "skills-repository",
    repository: dependency,
    assets: { plugin: "plugins-official/demo-plugin" },
  }]);
  const target = join(sandbox, "project");

  const result = installAssetsFixture(bundleRoot, target, sandbox, "opencode");
  assert.equal(result.status, 0, result.stderr || result.stdout);

  const checkout = join(target, ".cannbot", "dependencies", "asset-fixture", "skills-repository");
  const installedSkill = join(target, ".agents", "skills", "demo-skill");
  assert.equal(lstatSync(installedSkill).isSymbolicLink(), true);
  assert.equal(isAbsolute(readlinkSync(installedSkill)), false);
  assert.equal(realpathSync(installedSkill), realpathSync(join(checkout, "ops", "demo-skill")));
  assert.equal(
    existsSync(join(target, ".cannbot", "plugins", "asset-fixture", "hooks", "hooks.json")),
    true,
  );
  const instructions = readFileSync(join(target, "AGENTS.md"), "utf8");
  assert.match(instructions, /# Demo Plugin/);
  assert.equal(instructions.match(/<!-- cannbot:asset-fixture:start -->/g)?.length, 1);
  // The Skill path in the dependency instructions is rewritten to the installed location.
  assert.ok(instructions.includes(join(target, ".agents", "skills", "demo-skill") + "/"));

  const record = readPluginRecord(target, "opencode", "asset-fixture");
  assert.deepEqual(record.dependencies, [join(".cannbot", "dependencies", "asset-fixture", "skills-repository")]);
  assert.deepEqual(record.dependencyAssets, [{
    dependency: "skills-repository",
    skills: ["demo-skill"],
    hooks: true,
    agentsMd: true,
  }]);

  // Reinstalling is idempotent: the same links, one managed instructions block.
  const again = installAssetsFixture(bundleRoot, target, sandbox, "opencode");
  assert.equal(again.status, 0, again.stderr || again.stdout);
  assert.equal(lstatSync(installedSkill).isSymbolicLink(), true);
  assert.equal(
    readFileSync(join(target, "AGENTS.md"), "utf8").match(/<!-- cannbot:asset-fixture:start -->/g)?.length,
    1,
  );
});

test("Codex native plugin receives dependency Skills", () => {
  const sandbox = createSandbox("cannbot-dep-assets-codex-");
  const dependency = createDependencyRepository(sandbox, "skills-repository", manifestSkillFiles);
  const bundleRoot = createAssetsPluginBundle(sandbox, [{
    name: "skills-repository",
    repository: dependency,
    assets: { plugin: "plugins-official/demo-plugin" },
  }]);
  const target = join(sandbox, "project");

  const result = installAssetsFixture(bundleRoot, target, sandbox, "codex");
  assert.equal(result.status, 0, result.stderr || result.stdout);
  const checkoutSkill = join(target, ".cannbot", "dependencies", "asset-fixture", "skills-repository", "ops", "demo-skill");
  const projectSkill = join(target, ".agents", "skills", "demo-skill");
  const nativeSkill = join(sandbox, "home", "plugins", "asset-fixture", "skills", "demo-skill");
  assert.equal(realpathSync(projectSkill), realpathSync(checkoutSkill));
  assert.equal(existsSync(join(nativeSkill, "SKILL.md")), true);
  assert.equal(readFileSync(join(nativeSkill, "SKILL.md"), "utf8"),
    readFileSync(join(checkoutSkill, "SKILL.md"), "utf8"));
});

test("dependency hooks register in Claude settings with the assembled plugin root", () => {
  const sandbox = createSandbox("cannbot-dep-assets-claude-");
  const dependency = createDependencyRepository(sandbox, "skills-repository", manifestSkillFiles);
  const bundleRoot = createAssetsPluginBundle(sandbox, [{
    name: "skills-repository",
    repository: dependency,
    assets: { plugin: "plugins-official/demo-plugin" },
  }]);
  const target = join(sandbox, "project");

  const result = installAssetsFixture(bundleRoot, target, sandbox, "claude");
  assert.equal(result.status, 0, result.stderr || result.stdout);
  const settings = JSON.parse(readFileSync(join(target, ".claude", "settings.json"), "utf8"));
  const command = settings.hooks.SessionStart[0].hooks[0].command;
  assert.ok(command.includes(join(target, ".cannbot", "plugins", "asset-fixture")));
  assert.equal(command.includes("${CLAUDE_PLUGIN_ROOT}"), false);
  assert.equal(
    existsSync(join(target, ".claude", "skills", "demo-skill", "SKILL.md")),
    true,
  );
});

test("inline assets override the manifest and a missing manifest is skipped", () => {
  const sandbox = createSandbox("cannbot-dep-assets-inline-");
  const inlineRepository = createDependencyRepository(sandbox, "inline-repository", {
    "ops/inline-skill/SKILL.md": ["---", "name: inline-skill", "description: Fixture", "---", ""].join("\n"),
    "plugins-official/no-manifest/.gitkeep": "",
  });
  const bareRepository = createDependencyRepository(sandbox, "bare-repository", {
    "plugins-official/no-manifest/.gitkeep": "",
  });
  const bundleRoot = createAssetsPluginBundle(sandbox, [
    {
      name: "inline-repository",
      repository: inlineRepository,
      assets: {
        plugin: "plugins-official/no-manifest",
        skills: { dir: "ops", names: ["inline-skill"] },
      },
    },
    {
      name: "bare-repository",
      repository: bareRepository,
      assets: { plugin: "plugins-official/no-manifest" },
    },
  ]);
  const target = join(sandbox, "project");

  const result = installAssetsFixture(bundleRoot, target, sandbox, "opencode");
  assert.equal(result.status, 0, result.stderr || result.stdout);
  assert.match(result.stdout, /bare-repository.*skipped/);

  const inlineSkill = join(target, ".agents", "skills", "inline-skill");
  assert.equal(lstatSync(inlineSkill).isSymbolicLink(), true);
  assert.equal(
    realpathSync(inlineSkill),
    realpathSync(join(target, ".cannbot", "dependencies", "asset-fixture", "inline-repository", "ops", "inline-skill")),
  );
  const record = readPluginRecord(target, "opencode", "asset-fixture");
  assert.deepEqual(record.dependencyAssets, [{
    dependency: "inline-repository",
    skills: ["inline-skill"],
    hooks: false,
    agentsMd: false,
  }]);
});

// The community channel is exercised against fixtures built inside the sandbox rather
// than tracked fixture directories, following the dependency test above: nothing here is
// subject to CodeCheck, OAT, or the package `files` field.
function writeSkill(root, name, { policy = null, script = null } = {}) {
  mkdirSync(root, { recursive: true });
  const frontmatter = ["---", `name: ${name}`, `description: Fixture skill ${name}`];
  if (policy !== null) frontmatter.push(`disable-model-invocation: ${policy}`);
  frontmatter.push("---", "");
  writeFileSync(join(root, "SKILL.md"), frontmatter.join("\n"));
  if (script) {
    mkdirSync(join(root, "scripts"), { recursive: true });
    writeFileSync(join(root, "scripts", script), "#!/bin/bash\nexit 0\n");
  }
}

function createCommunityBundle(sandbox, bundleName, plugins, sharedSkills = []) {
  const bundleRoot = join(sandbox, bundleName);
  const skillsRepository = join(bundleRoot, "skills-repository");
  mkdirSync(join(skillsRepository, ".git"), { recursive: true });
  writeFileSync(join(skillsRepository, "LICENSE"), "fixture skills license\n");
  mkdirSync(join(bundleRoot, "plugins-community"), { recursive: true });
  // assemblePlugins stamps the repository licence onto official plugins, so it must exist
  // even in a bundle that only carries community ones.
  mkdirSync(join(bundleRoot, "plugins-official"), { recursive: true });
  writeFileSync(join(bundleRoot, "plugins-official", "LICENSE"), "fixture plugin license\n");
  for (const skill of sharedSkills) writeSkill(join(skillsRepository, skill), skill);

  const created = [];
  for (const plugin of plugins) {
    const pluginRoot = join(bundleRoot, "plugins-community", plugin.directoryName);
    mkdirSync(join(pluginRoot, ".claude-plugin"), { recursive: true });
    mkdirSync(join(pluginRoot, "agents"), { recursive: true });
    writeFileSync(join(pluginRoot, ".claude-plugin", "plugin.json"), JSON.stringify({
      name: plugin.name,
      version: "0.2.0",
      description: `Community fixture ${plugin.name}`,
      agents: ["./agents/fixture-agent.md"],
    }));
    writeFileSync(join(pluginRoot, "plugin-sources.json"), JSON.stringify({
      skillsRepository: "skills-repository",
      skillInstallMode: "symlink",
      skills: plugin.skills ?? [],
      preserveSkillInvocationPolicy: plugin.preserveSkillInvocationPolicy ?? true,
    }));

    const localSkills = plugin.localSkills ?? [];
    for (const [index, name] of localSkills.entries()) {
      // The first local Skill declares a policy and the second omits the key, so one
      // fixture covers both states of the invocation-policy switch.
      writeSkill(join(pluginRoot, "skills", name), name, {
        policy: index === 0 ? "true" : null,
        script: index === 0 ? "check.sh" : null,
      });
    }

    const referenced = localSkills[0] ?? (plugin.skills ?? [])[0];
    writeFileSync(join(pluginRoot, "agents", "fixture-agent.md"), [
      "---",
      "name: fixture-agent",
      "description: Fixture agent",
      "---",
      "",
      "Run the gate:",
      "",
      "```bash",
      `bash skills/${referenced}/scripts/check.sh --target a2`,
      "```",
      "",
      "Place new material in the skills/ directory of the plugin.",
      "",
    ].join("\n"));
    created.push({ ...plugin, pluginRoot, localSkills });
  }
  return { bundleRoot, skillsRepository, plugins: created };
}

function installFromBundle(bundleRoot, pluginName, tool, sandbox, target) {
  const projectTarget = target ?? join(sandbox, `project-${tool}-${pluginName}`);
  mkdirSync(projectTarget, { recursive: true });
  const result = spawnSync(process.execPath, [
    cli, "install", pluginName, "--tool", tool, "--target", projectTarget, "--source", bundleRoot,
  ], {
    cwd: projectTarget,
    encoding: "utf8",
    env: {
      ...process.env,
      HOME: join(sandbox, "home"),
      XDG_CACHE_HOME: join(sandbox, "cache"),
      CANNBOT_SKIP_CODEX_PLUGIN_ADD: "1",
      CANNBOT_SKIP_OPENCODE_PLUGIN_ADD: "1",
    },
  });
  return { target: projectTarget, result };
}

const communityFixturePlugin = {
  name: "fixture-community",
  directoryName: "collaborative-fixture-long-directory-name",
  localSkills: ["fixture-policy-skill", "fixture-plain-skill"],
};

test("a community plugin installs under a directory name that differs from its manifest name", () => {
  const sandbox = createSandbox("cannbot-community-");
  const bundle = createCommunityBundle(sandbox, "bundle", [communityFixturePlugin]);
  assert.notEqual(communityFixturePlugin.directoryName, communityFixturePlugin.name);

  for (const tool of tools) {
    const { target, result } = installFromBundle(bundle.bundleRoot, communityFixturePlugin.name, tool, sandbox);
    assert.equal(result.status, 0, `${tool}: ${result.stderr || result.stdout}`);
    for (const skill of communityFixturePlugin.localSkills) {
      assert.equal(existsSync(join(skillRoot(target, tool), skill)), true, `${tool}: ${skill} missing`);
    }
    assert.equal(readPluginRecord(target, tool, communityFixturePlugin.name).plugin, communityFixturePlugin.name);
  }
});

test("installing a community plugin twice is idempotent", () => {
  const sandbox = createSandbox("cannbot-community-repeat-");
  const bundle = createCommunityBundle(sandbox, "bundle", [communityFixturePlugin]);
  const first = installFromBundle(bundle.bundleRoot, communityFixturePlugin.name, "claude", sandbox);
  assert.equal(first.result.status, 0, first.result.stderr || first.result.stdout);
  const registryPath = join(configRoot(first.target, "claude"), "cannbot-plugin.json");
  const before = readFileSync(registryPath, "utf8");

  const again = installFromBundle(
    bundle.bundleRoot, communityFixturePlugin.name, "claude", sandbox, first.target,
  );
  assert.equal(again.result.status, 0, again.result.stderr || again.result.stdout);
  assert.equal(readFileSync(registryPath, "utf8"), before);
});

test("agent bodies resolve Skill script paths after installation, and prose is left alone", () => {
  const sandbox = createSandbox("cannbot-agent-paths-");
  const bundle = createCommunityBundle(sandbox, "bundle", [communityFixturePlugin]);
  const referenced = communityFixturePlugin.localSkills[0];

  for (const tool of tools) {
    const { target, result } = installFromBundle(bundle.bundleRoot, communityFixturePlugin.name, tool, sandbox);
    assert.equal(result.status, 0, `${tool}: ${result.stderr || result.stdout}`);
    const agentPath = join(
      configRoot(target, tool), "agents", tool === "codex" ? "fixture-agent.toml" : "fixture-agent.md",
    );
    const body = readFileSync(agentPath, "utf8");
    const installedScript = join(skillRoot(target, tool), referenced, "scripts", "check.sh");

    assert.equal(existsSync(installedScript), true, `${tool}: installed script is missing`);
    assert.equal(
      body.includes(tool === "codex" ? JSON.stringify(installedScript).slice(1, -1) : installedScript),
      true,
      `${tool}: the executable path was not rewritten to the installed location`,
    );
    assert.doesNotMatch(body, new RegExp(`bash skills/${referenced}/`));
    // This sentence names the plugin's own skills/ directory, not a Skill, and stands.
    assert.match(body, /Place new material in the skills\/ directory of the plugin\./);
  }
});

test("model-infer workflow links and commands survive infer working directory changes", () => {
  const sandbox = createSandbox("cannbot-infer-paths-");
  const bundle = createCommunityBundle(sandbox, "bundle", [{
    ...communityFixturePlugin, name: "model-infer-optimize",
  }]);
  const pluginRoot = bundle.plugins[0].pluginRoot;
  const source = join(repositoryRoot, "plugins-official", "model-infer-optimize");
  cpSync(join(source, "workflows"), join(pluginRoot, "workflows"), { recursive: true });
  cpSync(join(source, "AGENTS.md"), join(pluginRoot, "AGENTS.md"));
  writeFileSync(join(pluginRoot, "agents", "fixture-agent.md"), [
    "---", "name: fixture-agent", "description: Fixture agent", "---",
    "Read `workflows/references/scenario-setup.md`.",
  ].join("\n"));

  for (const tool of tools) {
    const { target, result } = installFromBundle(bundle.bundleRoot, "model-infer-optimize", tool, sandbox);
    assert.equal(result.status, 0, `${tool}: ${result.stderr || result.stdout}`);
    const workflows = join(target, ".cannbot", "plugins", "model-infer-optimize", "workflows");
    for (const file of readdirSync(workflows, { recursive: true }).filter((name) => name.endsWith(".md"))) {
      const document = join(workflows, file);
      for (const [, link] of readFileSync(document, "utf8").matchAll(/\]\(([^)]+)\)/g)) {
        if (/^(?:https?:|#)/.test(link)) continue;
        assert.ok(existsSync(resolve(dirname(document), link.split("#")[0])), `${tool}: ${file}: ${link}`);
      }
    }
    const agent = readFileSync(join(configRoot(target, tool), "agents",
      tool === "codex" ? "fixture-agent.toml" : "fixture-agent.md"), "utf8");
    assert.ok(agent.includes(join(workflows, "references", "scenario-setup.md")));
    const workflow = readFileSync(join(workflows, "optimize-workflow.md"), "utf8");
    const command = workflow.match(/`(python3 [^`]*archive_progress\.py[^`]*)`/)[1];
    const infer = join(target, "cann-recipes-infer");
    const model = join(infer, "models", "example model");
    mkdirSync(join(model, "agentic"), { recursive: true });
    const progress = join(model, "agentic", "progress.md");
    for (const cwd of [target, infer, model]) {
      writeFileSync(progress, "Persistent\n<!-- ===== 以上为常驻区，不清除 ===== -->\n\n<!-- ===== 以下为工作区，阶段推进时归档并清空 ===== -->\n\nRound evidence\n");
      const archive = spawnSync("bash", ["-c", command.replaceAll("{model_dir}", model)], {
        cwd, encoding: "utf8", env: { ...process.env, WORKFLOW_DIR: workflows },
      });
      assert.equal(archive.status, 0, `${tool}, ${cwd}: ${archive.stderr}`);
      assert.doesNotMatch(readFileSync(progress, "utf8"), /Round evidence/);
      assert.match(readFileSync(join(model, "agentic", "progress_history.md"), "utf8"), /Round evidence/);
    }
  }
});

test("a plugin may keep the invocation policy its Skills were authored with", () => {
  const sandbox = createSandbox("cannbot-invocation-policy-");
  const preserved = createCommunityBundle(sandbox, "bundle-preserve", [{
    ...communityFixturePlugin, preserveSkillInvocationPolicy: true,
  }]);
  const rewritten = createCommunityBundle(sandbox, "bundle-rewrite", [{
    ...communityFixturePlugin,
    name: "fixture-community-rewrite",
    directoryName: "community-rewrite-directory",
    preserveSkillInvocationPolicy: false,
  }]);

  const readBuiltSkill = (bundle, plugin, skill) => {
    const outputRoot = join(bundle.bundleRoot, "dist");
    assemblePlugins(bundle.bundleRoot, outputRoot);
    return readFileSync(
      join(outputRoot, "plugins", plugin.directoryName, "skills", skill, "SKILL.md"),
      "utf8",
    );
  };

  const [policySkill, plainSkill] = communityFixturePlugin.localSkills;
  assert.match(
    readBuiltSkill(preserved, preserved.plugins[0], policySkill),
    /^disable-model-invocation: true$/m,
  );
  assert.match(
    readBuiltSkill(rewritten, rewritten.plugins[0], policySkill),
    /^disable-model-invocation: false$/m,
  );
  // The Skill that never declared the key has no key in either mode.
  for (const [bundle, plugin] of [[preserved, preserved.plugins[0]], [rewritten, rewritten.plugins[0]]]) {
    assert.doesNotMatch(readBuiltSkill(bundle, plugin, plainSkill), /disable-model-invocation/);
  }
});

test("symlinks inside a community plugin resolve within that plugin", () => {
  const marketplace = JSON.parse(readFileSync(join(repositoryRoot, ".claude-plugin", "marketplace.json"), "utf8"));
  // plugins/ forbids tracked symlinks outright (see the 120000 assertion above). A
  // community plugin may carry them, so the replacement assertion is containment.
  for (const plugin of marketplace.plugins.filter(
    (candidate) => typeof candidate.source === "string" && candidate.source.startsWith("./plugins-community/"),
  )) {
    const pluginDir = realpathSync(join(repositoryRoot, plugin.source));
    const tracked = spawnSync("git", ["ls-files", "-s", plugin.source.replace(/^\.\//, "")], {
      cwd: repositoryRoot,
      encoding: "utf8",
    });
    assert.equal(tracked.status, 0, tracked.stderr);
    for (const line of tracked.stdout.split("\n")) {
      if (!line.startsWith("120000 ")) continue;
      const path = join(repositoryRoot, line.split("\t").at(-1));
      const resolved = realpathSync(path);
      assert.equal(resolved.startsWith(pluginDir), true, `${path} resolves outside its plugin: ${resolved}`);
    }
  }
});


for (const source of sources) {
  test(`${source} retains triton runtime defaults and performance policy evaluator`, () => {
    const { target, sandbox } = installPlugin("triton-op-generator", "claude", source);
    const root = join(target, ".cannbot", "plugins", "triton-op-generator");
    const expected = JSON.parse(readFileSync(join(repositoryRoot, "plugins-official", "triton-op-generator", "config.json"), "utf8"));
    assert.deepEqual(JSON.parse(readFileSync(join(root, "config.json"), "utf8")), expected);
    assert.equal(existsSync(join(root, "workflows", "evaluate_performance.py")), true);
    assert.match(readFileSync(join(target, "CLAUDE.md"), "utf8"), /\.cannbot\/plugins\/triton-op-generator\/config\.json/);
    const override = join(target, "triton_op_generator.config.json");
    const content = JSON.stringify({ target_speedup: 1, target_policy: "each_required_case" });
    writeFileSync(override, content);
    const args = [cli, "install", "triton-op-generator", "--tool", "claude", "--target", target];
    if (source === "repository") args.push("--source", repositoryRoot, "--skills", join(repositoryRoot, "vendor", "cannbot-skills"));
    const result = spawnSync(process.execPath, args, {
      cwd: target, encoding: "utf8",
      env: { ...process.env, HOME: join(sandbox, "home"), XDG_CACHE_HOME: join(sandbox, "cache") },
    });
    assert.equal(result.status, 0, result.stderr || result.stdout);
    assert.equal(readFileSync(override, "utf8"), content);
    assert.deepEqual(JSON.parse(readFileSync(join(root, "config.json"), "utf8")), expected);
  });
}

// Exercise the complete installer with committed local Git dependencies.
function dependencyExposureFixture(exposure) {
  const sandbox = createSandbox("cannbot-dependency-expose-");
  const dependency = createDependencyRepository(sandbox, "dependency-repository", { "value.txt": "dependency bytes\n" });
  const definition = { name: "fixture-dependency", repository: dependency };
  if (exposure !== undefined) definition.expose = exposure;
  const bundle = createAssetsPluginBundle(sandbox, [definition]);
  mkdirSync(join(bundle, "plugins-official", "asset-fixture", "skills"));
  const target = join(sandbox, "project");
  mkdirSync(target);
  return { sandbox, bundle, target };
}

function installExposureFixture(fixture) {
  return spawnSync(process.execPath, [
    cli, "install", "asset-fixture", "--tool", "dsh", "--target", fixture.target, "--source", fixture.bundle,
  ], {
    cwd: fixture.sandbox,
    encoding: "utf8",
    env: { ...process.env, GIT_ALLOW_PROTOCOL: "file", CANNBOT_SKIP_DEPENDENCY_REPOS: "0" },
  });
}

for (const exposure of ["../outside-link", "nested/../../outside-link", "../project-other/outside-link"]) {
  test(`dependency expose rejects a path outside the project: ${exposure}`, () => {
    const f = dependencyExposureFixture(exposure);
    const original = join(f.sandbox, "original");
    const outside = resolve(f.target, exposure);
    mkdirSync(original);
    mkdirSync(dirname(outside), { recursive: true });
    writeFileSync(join(original, "sentinel.txt"), "outside bytes must remain\n");
    symlinkSync(original, outside, "dir");
    const before = lstatSync(outside);
    const result = installExposureFixture(f);
    assert.equal(result.status, 1, result.stdout + result.stderr);
    assert.equal(readlinkSync(outside), original);
    assert.equal(lstatSync(outside).ino, before.ino);
    assert.equal(readFileSync(join(original, "sentinel.txt"), "utf8"), "outside bytes must remain\n");
  });
}

test("dependency expose rejects an existing parent symlink leading outside the project", () => {
  const f = dependencyExposureFixture("linked-parent/dependency");
  const outside = join(f.sandbox, "outside");
  mkdirSync(outside);
  writeFileSync(join(outside, "sentinel.txt"), "outside directory bytes\n");
  symlinkSync(outside, join(f.target, "linked-parent"), "dir");
  const result = installExposureFixture(f);
  assert.equal(result.status, 1, result.stdout + result.stderr);
  assert.equal(existsSync(join(outside, "dependency")), false);
  assert.equal(readlinkSync(join(f.target, "linked-parent")), outside);
  assert.equal(readFileSync(join(outside, "sentinel.txt"), "utf8"), "outside directory bytes\n");
});

test("dependency expose replaces its final symlink without following its outside target", () => {
  const f = dependencyExposureFixture("dependency");
  const original = join(f.sandbox, "outside");
  mkdirSync(original);
  writeFileSync(join(original, "sentinel.txt"), "final target bytes\n");
  symlinkSync(original, join(f.target, "dependency"), "dir");
  const result = installExposureFixture(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.equal(realpathSync(join(f.target, "dependency")),
    realpathSync(join(f.target, ".cannbot", "dependencies", "asset-fixture", "fixture-dependency")));
  assert.equal(readFileSync(join(original, "sentinel.txt"), "utf8"), "final target bytes\n");
});

test("dependency expose accepts a parent symlink that stays inside the project", () => {
  const f = dependencyExposureFixture("linked-parent/dependency");
  mkdirSync(join(f.target, "real-parent"));
  symlinkSync(join(f.target, "real-parent"), join(f.target, "linked-parent"), "dir");
  const result = installExposureFixture(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.equal(readFileSync(join(f.target, "real-parent", "dependency", "value.txt"), "utf8"), "dependency bytes\n");
});

test("dependency expose accepts a project target that is itself a symlink", () => {
  const f = dependencyExposureFixture("dependency");
  const real = join(f.sandbox, "real-project");
  mkdirSync(real);
  const link = join(f.sandbox, "project-link");
  symlinkSync(real, link, "dir");
  f.target = link;
  const result = installExposureFixture(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.equal(readFileSync(join(real, "dependency", "value.txt"), "utf8"), "dependency bytes\n");
  assert.equal(readlinkSync(link), real);
});

test("dependency expose accepts a newly created target with missing parent directories", () => {
  const f = dependencyExposureFixture("dependency");
  f.target = join(f.sandbox, "missing", "parents", "project");
  const result = installExposureFixture(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.equal(readFileSync(join(f.target, "dependency", "value.txt"), "utf8"), "dependency bytes\n");
});

for (const exposure of [".dependency", "..dependency", "dependency..name"]) {
  test(`dependency expose keeps legal relative child names: ${exposure}`, () => {
    const f = dependencyExposureFixture(exposure);
    const result = installExposureFixture(f);
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.equal(readFileSync(join(f.target, exposure, "value.txt"), "utf8"), "dependency bytes\n");
  });
}

test("dependency expose accepts an existing nested parent", () => {
  const f = dependencyExposureFixture("nested/dependency");
  mkdirSync(join(f.target, "nested"));
  const result = installExposureFixture(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.equal(readFileSync(join(f.target, "nested", "dependency", "value.txt"), "utf8"), "dependency bytes\n");
});

test("dependency expose preserves the existing failure for a missing alias parent", () => {
  const f = dependencyExposureFixture("missing/dependency");
  const result = installExposureFixture(f);
  assert.equal(result.status, 1, result.stdout + result.stderr);
  assert.equal(existsSync(join(f.target, "missing")), false);
});

for (const exposure of [undefined, null, false, 0, ""]) {
  test(`dependency expose retains an omitted or false-valued declaration: ${String(exposure)}`, () => {
    const f = dependencyExposureFixture(exposure);
    const result = installExposureFixture(f);
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.equal(readFileSync(join(f.target, ".cannbot", "dependencies", "asset-fixture", "fixture-dependency", "value.txt"), "utf8"),
      "dependency bytes\n");
  });
}

for (const exposure of [true, 1, {}, []]) {
  test(`dependency expose rejects a truthy non-string declaration: ${JSON.stringify(exposure)}`, () => {
    const f = dependencyExposureFixture(exposure);
    writeFileSync(join(f.target, "sentinel.txt"), "project bytes\n");
    const result = installExposureFixture(f);
    assert.equal(result.status, 1, result.stdout + result.stderr);
    assert.equal(readFileSync(join(f.target, "sentinel.txt"), "utf8"), "project bytes\n");
  });
}

test("dependency expose keeps an existing real destination directory", () => {
  const f = dependencyExposureFixture("dependency");
  const destination = join(f.target, "dependency");
  mkdirSync(destination);
  writeFileSync(join(destination, "sentinel.txt"), "local directory bytes\n");
  const result = installExposureFixture(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.equal(lstatSync(destination).isDirectory(), true);
  assert.equal(lstatSync(destination).isSymbolicLink(), false);
  assert.equal(readFileSync(join(destination, "sentinel.txt"), "utf8"), "local directory bytes\n");
});

// Real version changes in plugin-install.json must also affect repeated installs.
function dependencyRefGit(repository, ...args) {
  const result = spawnSync("git", ["-C", repository, ...args], { encoding: "utf8" });
  assert.equal(result.status, 0, result.stdout + result.stderr);
  return result.stdout.trim();
}

function dependencyRefFixture(initialRef) {
  const sandbox = createSandbox("cannbot-dependency-ref-");
  const remote = createDependencyRepository(sandbox, "dependency-remote", { "value.txt": "one\n" });
  const one = dependencyRefGit(remote, "rev-parse", "HEAD");
  dependencyRefGit(remote, "branch", "release-one");
  dependencyRefGit(remote, "tag", "version-one");
  writeFileSync(join(remote, "value.txt"), "two\n");
  writeFileSync(join(remote, "only-two.txt"), "version two file\n");
  dependencyRefGit(remote, "add", "value.txt", "only-two.txt");
  dependencyRefGit(remote, "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "--quiet", "-m", "two");
  const two = dependencyRefGit(remote, "rev-parse", "HEAD");
  dependencyRefGit(remote, "branch", "release-two");
  dependencyRefGit(remote, "tag", "version-two");
  const dependency = { name: "fixture-dependency", repository: pathToFileURL(remote).href, expose: "dependency", required: true };
  if (initialRef !== undefined) dependency.ref = initialRef;
  const bundle = createAssetsPluginBundle(sandbox, [dependency]);
  const plugin = join(bundle, "plugins-official", "asset-fixture");
  mkdirSync(join(plugin, "skills"));
  const target = join(sandbox, "project");
  mkdirSync(target);
  const checkout = join(target, ".cannbot", "dependencies", "asset-fixture", "fixture-dependency");
  return { sandbox, remote, one, two, dependency, bundle, plugin, target, checkout };
}

function installDependencyRef(fixture) {
  writeFileSync(join(fixture.plugin, "plugin-install.json"), JSON.stringify({ dependencies: [fixture.dependency] }));
  return spawnSync(process.execPath, [
    cli, "install", "asset-fixture", "--tool", "dsh", "--target", fixture.target, "--source", fixture.bundle,
  ], {
    cwd: fixture.sandbox,
    encoding: "utf8",
    env: { ...process.env, GIT_ALLOW_PROTOCOL: "file", CANNBOT_SKIP_DEPENDENCY_REPOS: "0" },
  });
}

for (const [first, next, expected] of [
  ["release-one", "release-two", "two"],
  ["release-two", "release-one", "one"],
  ["version-one", "version-two", "two"],
  ["release-one", "version-two", "two"],
  ["version-one", "release-two", "two"],
]) {
  test(`dependency ref reinstall selects the changed declaration: ${first} to ${next}`, () => {
    const f = dependencyRefFixture(first);
    let result = installDependencyRef(f);
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.equal(dependencyRefGit(f.checkout, "rev-parse", "HEAD"), first.endsWith("one") ? f.one : f.two);
    f.dependency.ref = next;
    result = installDependencyRef(f);
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.equal(dependencyRefGit(f.checkout, "rev-parse", "HEAD"), f[expected]);
    assert.equal(readFileSync(join(f.target, "dependency", "value.txt"), "utf8"), `${expected}\n`);
  });
}

test("dependency ref reinstall follows the branch when a same-named tag exists", () => {
  const f = dependencyRefFixture("release-one");
  dependencyRefGit(f.remote, "tag", "release-two", f.one);
  let result = installDependencyRef(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  f.dependency.ref = "release-two";
  result = installDependencyRef(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.equal(dependencyRefGit(f.checkout, "rev-parse", "HEAD"), f.two);
  assert.equal(readFileSync(join(f.target, "dependency", "value.txt"), "utf8"), "two\n");
});

test("dependency ref reinstall updates the same explicit branch", () => {
  const f = dependencyRefFixture("release-one");
  let result = installDependencyRef(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  dependencyRefGit(f.remote, "checkout", "--quiet", "release-one");
  writeFileSync(join(f.remote, "value.txt"), "advanced\n");
  dependencyRefGit(f.remote, "add", "value.txt");
  dependencyRefGit(f.remote, "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "--quiet", "-m", "advance");
  const expected = dependencyRefGit(f.remote, "rev-parse", "HEAD");
  result = installDependencyRef(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.equal(dependencyRefGit(f.checkout, "rev-parse", "HEAD"), expected);
  assert.equal(readFileSync(join(f.target, "dependency", "value.txt"), "utf8"), "advanced\n");
});

test("dependency ref reinstall retains tracking-branch updates when ref is omitted", () => {
  const f = dependencyRefFixture(undefined);
  let result = installDependencyRef(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  const branch = dependencyRefGit(f.checkout, "symbolic-ref", "--short", "HEAD");
  writeFileSync(join(f.remote, "value.txt"), "default advanced\n");
  dependencyRefGit(f.remote, "add", "value.txt");
  dependencyRefGit(f.remote, "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "--quiet", "-m", "default advance");
  const expected = dependencyRefGit(f.remote, "rev-parse", "HEAD");
  result = installDependencyRef(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.equal(dependencyRefGit(f.checkout, "symbolic-ref", "--short", "HEAD"), branch);
  assert.equal(dependencyRefGit(f.checkout, "rev-parse", "HEAD"), expected);
  assert.equal(readFileSync(join(f.target, "dependency", "value.txt"), "utf8"), "default advanced\n");
});

test("dependency ref reinstall keeps the existing checkout when fetching a missing ref fails", () => {
  const f = dependencyRefFixture("release-one");
  let result = installDependencyRef(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  f.dependency.ref = "missing-ref";
  result = installDependencyRef(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.equal(dependencyRefGit(f.checkout, "rev-parse", "HEAD"), f.one);
  assert.equal(readFileSync(join(f.target, "dependency", "value.txt"), "utf8"), "one\n");
});

test("dependency ref reinstall preserves dirty files when changing refs would overwrite them", () => {
  const f = dependencyRefFixture("release-one");
  let result = installDependencyRef(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  writeFileSync(join(f.checkout, "value.txt"), "local uncommitted bytes\n");
  f.dependency.ref = "release-two";
  result = installDependencyRef(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.equal(dependencyRefGit(f.checkout, "rev-parse", "HEAD"), f.one);
  assert.equal(readFileSync(join(f.target, "dependency", "value.txt"), "utf8"), "local uncommitted bytes\n");
});

test("dependency ref reinstall rejects an unexpected origin without changing checkout bytes", () => {
  const f = dependencyRefFixture("release-one");
  let result = installDependencyRef(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  const other = createDependencyRepository(f.sandbox, "other-remote", { "value.txt": "other\n" });
  dependencyRefGit(f.checkout, "remote", "set-url", "origin", pathToFileURL(other).href);
  f.dependency.ref = "release-two";
  result = installDependencyRef(f);
  assert.equal(result.status, 1, result.stdout + result.stderr);
  assert.equal(dependencyRefGit(f.checkout, "rev-parse", "HEAD"), f.one);
  assert.equal(readFileSync(join(f.target, "dependency", "value.txt"), "utf8"), "one\n");
});

test("dependency ref reinstall can remove an explicit branch and retain its upstream", () => {
  const f = dependencyRefFixture("release-one");
  for (let count = 0; count < 2; count += 1) {
    const result = installDependencyRef(f);
    assert.equal(result.status, 0, result.stdout + result.stderr);
  }
  dependencyRefGit(f.remote, "checkout", "--quiet", "release-one");
  writeFileSync(join(f.remote, "value.txt"), "after removing ref\n");
  dependencyRefGit(f.remote, "add", "value.txt");
  dependencyRefGit(f.remote, "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "--quiet", "-m", "advance after ref removal");
  const expected = dependencyRefGit(f.remote, "rev-parse", "HEAD");
  delete f.dependency.ref;
  const result = installDependencyRef(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.equal(dependencyRefGit(f.checkout, "symbolic-ref", "--short", "HEAD"), "release-one");
  assert.equal(dependencyRefGit(f.checkout, "rev-parse", "HEAD"), expected);
  assert.equal(readFileSync(join(f.target, "dependency", "value.txt"), "utf8"), "after removing ref\n");
});

test("dependency ref reinstall preserves untracked bytes that a ref switch would overwrite", () => {
  const f = dependencyRefFixture("release-one");
  let result = installDependencyRef(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  writeFileSync(join(f.checkout, "only-two.txt"), "local untracked bytes\n");
  f.dependency.ref = "release-two";
  result = installDependencyRef(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.equal(dependencyRefGit(f.checkout, "rev-parse", "HEAD"), f.one);
  assert.equal(readFileSync(join(f.target, "dependency", "only-two.txt"), "utf8"), "local untracked bytes\n");
  assert.equal(readFileSync(join(f.target, "dependency", "value.txt"), "utf8"), "one\n");
});

for (const reference of ["-c", "release-two:refs/heads/unrequested"]) {
  test(`dependency ref reinstall treats an invalid ref as data: ${reference}`, () => {
    const f = dependencyRefFixture("release-one");
    let result = installDependencyRef(f);
    assert.equal(result.status, 0, result.stdout + result.stderr);
    f.dependency.ref = reference;
    result = installDependencyRef(f);
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.equal(dependencyRefGit(f.checkout, "rev-parse", "HEAD"), f.one);
    assert.equal(readFileSync(join(f.target, "dependency", "value.txt"), "utf8"), "one\n");
    const unwanted = spawnSync("git", ["-C", f.checkout, "show-ref", "--verify", "--quiet", "refs/heads/unrequested"]);
    assert.notEqual(unwanted.status, 0);
  });
}

test("dependency ref reinstall preserves local commits when the branch has diverged", () => {
  const f = dependencyRefFixture("release-one");
  let result = installDependencyRef(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  writeFileSync(join(f.checkout, "value.txt"), "local committed bytes\n");
  dependencyRefGit(f.checkout, "add", "value.txt");
  dependencyRefGit(f.checkout, "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "--quiet", "-m", "local commit");
  const local = dependencyRefGit(f.checkout, "rev-parse", "HEAD");
  dependencyRefGit(f.remote, "checkout", "--quiet", "release-one");
  writeFileSync(join(f.remote, "value.txt"), "different remote bytes\n");
  dependencyRefGit(f.remote, "add", "value.txt");
  dependencyRefGit(f.remote, "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "--quiet", "-m", "remote divergence");
  result = installDependencyRef(f);
  assert.equal(result.status, 0, result.stdout + result.stderr);
  assert.equal(dependencyRefGit(f.checkout, "rev-parse", "HEAD"), local);
  assert.equal(readFileSync(join(f.target, "dependency", "value.txt"), "utf8"), "local committed bytes\n");
});


test("a declared plugin initializer delegates to the standard installer exactly once", () => {
  const sandbox = createSandbox("cannbot-initializer-");
  const bundle = createAssetsPluginBundle(sandbox, []);
  const pluginRoot = join(bundle, "plugins-official/asset-fixture");
  mkdirSync(join(pluginRoot, "skills"), { recursive: true });
  writeFileSync(join(pluginRoot, "plugin-install.json"), JSON.stringify({ initializer: "initialize.mjs" }));
  writeFileSync(join(pluginRoot, "initialize.mjs"), `
    import { appendFileSync } from 'node:fs';
    import { join } from 'node:path';
    export async function initialize({ options, install }) {
      appendFileSync(join(options.target, 'initializer-calls.txt'), 'called\\n');
      return install(options);
    }
  `);
  const target = join(sandbox, "target");
  const result = installAssetsFixture(bundle, target, sandbox, "dsh");
  assert.equal(result.status, 0, result.stderr || result.stdout);
  assert.equal(readFileSync(join(target, "initializer-calls.txt"), "utf8"), "called\n");
  assert.equal(readPluginRecord(target, "dsh", "asset-fixture").plugin, "asset-fixture");
});

for (const mode of ["relative escape", "absolute path", "symlink escape", "missing export"]) {
  test(`plugin initializer rejects ${mode} before installing`, () => {
    const sandbox = createSandbox("cannbot-initializer-invalid-");
    const bundle = createAssetsPluginBundle(sandbox, []);
    const pluginRoot = join(bundle, "plugins-official/asset-fixture");
  mkdirSync(join(pluginRoot, "skills"), { recursive: true });
    const outside = join(sandbox, "outside.mjs");
    writeFileSync(outside, "throw new Error('outside initializer executed');\n");
    let initializer = "initialize.mjs";
    if (mode === "relative escape") initializer = "../../../outside.mjs";
    if (mode === "absolute path") initializer = outside;
    if (mode === "symlink escape") symlinkSync(outside, join(pluginRoot, initializer));
    if (mode === "missing export") writeFileSync(join(pluginRoot, initializer), "export const unrelated = true;\n");
    writeFileSync(join(pluginRoot, "plugin-install.json"), JSON.stringify({ initializer }));
    const target = join(sandbox, "target");
    const result = installAssetsFixture(bundle, target, sandbox, "dsh");
    assert.notEqual(result.status, 0);
    assert.match(result.stderr, /initializer must (?:be a file inside the plugin|export initialize)/);
    assert.doesNotMatch(result.stderr, /outside initializer executed/);
    assert.equal(existsSync(join(target, ".dsh/cannbot-plugin.json")), false);
  });
}

test("shared dependencies keep one immutable revision per commit", () => {
  const sandbox = createSandbox("cannbot-shared-dependency-");
  const remote = createDependencyRepository(sandbox, "shared-remote", { "value.txt": "one\n" });
  const first = dependencyRefGit(remote, "rev-parse", "HEAD").slice(0, 12);
  const bundle = createAssetsPluginBundle(sandbox, [{
    name: "shared-dependency",
    repository: remote,
    shared: true,
  }]);
  mkdirSync(join(bundle, "plugins-official", "asset-fixture", "skills"), { recursive: true });
  const target = join(sandbox, "project");
  const install = () => installAssetsFixture(bundle, target, sandbox, "dsh");
  let result = install();
  assert.equal(result.status, 0, result.stderr || result.stdout);
  const dependencyRoot = join(target, ".cannbot", "dependencies", "asset-fixture");
  const live = join(dependencyRoot, "shared-dependency");
  const sharedRoot = join(dependencyRoot, ".shared", "shared-dependency");
  assert.equal(lstatSync(live).isSymbolicLink(), true);
  assert.equal(basename(realpathSync(live)), `rev-${first}`);
  assert.equal(readFileSync(join(live, "value.txt"), "utf8"), "one\n");

  result = install();
  assert.equal(result.status, 0, result.stderr || result.stdout);
  assert.deepEqual(readdirSync(sharedRoot).filter((name) => name.startsWith("rev-")), [`rev-${first}`]);

  writeFileSync(join(remote, "value.txt"), "two\n");
  dependencyRefGit(remote, "add", "value.txt");
  dependencyRefGit(remote, "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "--quiet", "-m", "two");
  const second = dependencyRefGit(remote, "rev-parse", "HEAD").slice(0, 12);
  result = install();
  assert.equal(result.status, 0, result.stderr || result.stdout);
  assert.equal(basename(realpathSync(live)), `rev-${second}`);
  assert.equal(readFileSync(join(live, "value.txt"), "utf8"), "two\n");
  assert.equal(readFileSync(join(sharedRoot, `rev-${first}`, "value.txt"), "utf8"), "one\n");
});

test("shared dependencies pin an existing checkout without cloning it again", () => {
  const sandbox = createSandbox("cannbot-shared-migrate-");
  const remote = createDependencyRepository(sandbox, "shared-remote", { "value.txt": "one\n" });
  const first = dependencyRefGit(remote, "rev-parse", "HEAD").slice(0, 12);
  const bundle = createAssetsPluginBundle(sandbox, [{
    name: "shared-dependency",
    repository: remote,
    shared: true,
  }]);
  mkdirSync(join(bundle, "plugins-official", "asset-fixture", "skills"), { recursive: true });
  const target = join(sandbox, "project");
  const dependencyRoot = join(target, ".cannbot", "dependencies", "asset-fixture");
  const live = join(dependencyRoot, "shared-dependency");
  mkdirSync(dependencyRoot, { recursive: true });
  const cloned = spawnSync("git", ["clone", "--quiet", remote, live], {
    encoding: "utf8",
    env: { ...process.env, GIT_ALLOW_PROTOCOL: "file" },
  });
  assert.equal(cloned.status, 0, cloned.stderr || cloned.stdout);
  writeFileSync(join(live, "local.txt"), "kept\n");
  const result = installAssetsFixture(bundle, target, sandbox, "dsh");
  assert.equal(result.status, 0, result.stderr || result.stdout);
  assert.equal(lstatSync(live).isSymbolicLink(), true);
  assert.equal(readFileSync(join(live, "value.txt"), "utf8"), "one\n");
  assert.equal(readFileSync(join(live, "local.txt"), "utf8"), "kept\n");
  const revision = join(dependencyRoot, ".shared", "shared-dependency", `rev-${first}`);
  assert.equal(readFileSync(join(revision, "local.txt"), "utf8"), "kept\n");
});

test("shared dependencies defer markdown cleanup until skills are resolved and keep revisions immutable", () => {
  const sandbox = createSandbox("cannbot-shared-cleaner-");
  const remote = createDependencyRepository(sandbox, "shared-cleaner-remote", { "value.txt": "one\n" });
  const first = dependencyRefGit(remote, "rev-parse", "HEAD").slice(0, 12);

  const plugin = "shared-cleaner-fixture";
  const bundleRoot = join(sandbox, "bundle");
  const pluginRoot = join(bundleRoot, "plugins-official", plugin);
  const skillsRepository = join(bundleRoot, "skills-repository");
  const fixtureSkill = join(skillsRepository, "fixture-skill");
  mkdirSync(join(pluginRoot, ".claude-plugin"), { recursive: true });
  mkdirSync(join(fixtureSkill, "scripts"), { recursive: true });
  mkdirSync(join(skillsRepository, ".git"));
  writeFileSync(join(pluginRoot, ".claude-plugin", "plugin.json"), JSON.stringify({
    name: plugin,
    version: "1.0.0",
    description: "Shared cleaner fixture",
  }));
  writeFileSync(join(pluginRoot, "plugin-sources.json"), JSON.stringify({
    skillsRepository: "skills-repository",
    skillInstallMode: "symlink",
    skills: ["fixture-skill"],
  }));
  writeFileSync(join(fixtureSkill, "SKILL.md"), [
    "---",
    "name: fixture-skill",
    "description: Test fixture",
    "---",
    "",
  ].join("\n"));
  writeFileSync(join(fixtureSkill, "scripts", "clean_markdown.py"), [
    "import argparse",
    "from pathlib import Path",
    "parser = argparse.ArgumentParser()",
    "parser.add_argument('--dir', required=True)",
    "parser.add_argument('--no-backup', action='store_true')",
    "parser.add_argument('--quiet', action='store_true')",
    "args = parser.parse_args()",
    "marker = Path(args.dir, '.cleaned-by-skill')",
    "count = int(marker.read_text().strip()) + 1 if marker.exists() else 1",
    "marker.write_text(f'{count}\\n')",
    "",
  ].join("\n"));
  writeFileSync(join(pluginRoot, "plugin-install.json"), JSON.stringify({
    dependencies: [{
      name: "shared-dependency",
      repository: remote,
      expose: "shared-dependency",
      cleanMarkdownWithSkill: "fixture-skill",
      shared: true,
    }],
  }));

  const target = join(sandbox, "project");
  mkdirSync(target);
  const runInstall = () => spawnSync(process.execPath, [
    cli,
    "install",
    plugin,
    "--tool",
    "dsh",
    "--target",
    target,
    "--source",
    bundleRoot,
  ], {
    cwd: target,
    encoding: "utf8",
    env: {
      ...process.env,
      HOME: join(sandbox, "home"),
      XDG_CACHE_HOME: join(sandbox, "cache"),
      CANNBOT_SKIP_DEPENDENCY_REPOS: "0",
      GIT_ALLOW_PROTOCOL: "file",
    },
  });

  let result = runInstall();
  assert.equal(result.status, 0, result.stderr || result.stdout);
  const dependencyRoot = join(target, ".cannbot", "dependencies", plugin);
  const live = join(dependencyRoot, "shared-dependency");
  const sharedRoot = join(dependencyRoot, ".shared", "shared-dependency");
  assert.equal(lstatSync(live).isSymbolicLink(), true);
  assert.equal(basename(realpathSync(live)), `rev-${first}`);
  assert.equal(readFileSync(join(live, ".cleaned-by-skill"), "utf8"), "1\n");

  result = runInstall();
  assert.equal(result.status, 0, result.stderr || result.stdout);
  assert.equal(readFileSync(join(sharedRoot, `rev-${first}`, ".cleaned-by-skill"), "utf8"), "1\n");

  writeFileSync(join(remote, "value.txt"), "two\n");
  dependencyRefGit(remote, "add", "value.txt");
  dependencyRefGit(remote, "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "--quiet", "-m", "two");
  const second = dependencyRefGit(remote, "rev-parse", "HEAD").slice(0, 12);
  result = runInstall();
  assert.equal(result.status, 0, result.stderr || result.stdout);
  assert.equal(basename(realpathSync(live)), `rev-${second}`);
  assert.equal(readFileSync(join(sharedRoot, `rev-${second}`, ".cleaned-by-skill"), "utf8"), "1\n");
  assert.equal(readFileSync(join(sharedRoot, `rev-${first}`, ".cleaned-by-skill"), "utf8"), "1\n");
});

for (const [tool, ownerTool] of [["codex", "opencode"], ["opencode", "codex"], ["codex", "codex"]]) {
  test(`${tool} keeps a retired Skill owned by another plugin in ${ownerTool}`, () => {
    const { target } = installPlugin("model-infer-optimize", tool, "package");
    const retired = join(skillRoot(target, tool), "model-infer-superkernel");
    mkdirSync(retired);
    writeFileSync(join(retired, "SKILL.md"), "shared user content");
    const installedPath = relative(target, retired);
    const registryPath = join(configRoot(target, tool), "cannbot-plugin.json");
    const registry = JSON.parse(readFileSync(registryPath, "utf8"));
    registry.plugins.find((item) => item.plugin === "model-infer-optimize").skills.push(installedPath);
    writeFileSync(registryPath, JSON.stringify(registry));
    const ownerPath = join(configRoot(target, ownerTool), "cannbot-plugin.json");
    mkdirSync(dirname(ownerPath), { recursive: true });
    const owners = existsSync(ownerPath) ? JSON.parse(readFileSync(ownerPath, "utf8")) : { plugins: [] };
    owners.plugins.push({ plugin: "custom-superkernel-workflow", skills: [installedPath] });
    writeFileSync(ownerPath, JSON.stringify(owners));
    const result = spawnSync(process.execPath, [cli, "install", "model-infer-optimize",
      "--tool", tool, "--target", target], { encoding: "utf8", env: {
      ...process.env, CANNBOT_SKIP_CODEX_PLUGIN_ADD: "1", CANNBOT_SKIP_OPENCODE_PLUGIN_ADD: "1",
      CANNBOT_SKIP_DEPENDENCY_REPOS: "1",
    } });
    assert.equal(result.status, 0, result.stderr || result.stdout);
    assert.equal(readFileSync(join(retired, "SKILL.md"), "utf8"), "shared user content");
    assert.equal(existsSync(join(target, ".cannbot/retired-skills")), false);
    assert.ok(JSON.parse(readFileSync(ownerPath, "utf8")).plugins
      .some((item) => item.plugin === "custom-superkernel-workflow" && item.skills.includes(installedPath)));
  });
}

test("a missing target value cannot use the next flag as a directory", () => {
  const sandbox = createSandbox("cannbot-missing-install-target-");
  const pluginRoot = join(sandbox, "plugin");
  const manifest = join(pluginRoot, ".claude-plugin", "plugin.json");
  const skill = join(pluginRoot, "skills", "fixture-hello", "SKILL.md");
  mkdirSync(dirname(manifest), { recursive: true });
  mkdirSync(dirname(skill), { recursive: true });
  writeFileSync(manifest, JSON.stringify({
    name: "cli-target-fixture",
    version: "1.0.0",
    description: "Local install argument fixture",
  }));
  writeFileSync(skill, "---\nname: fixture-hello\ndescription: local fixture\n---\n");

  const run = (...args) => spawnSync(process.execPath, [
    cli, "install", "cli-target-fixture", "--tool", "dsh",
    "--plugin-dir", pluginRoot, ...args,
  ], { cwd: sandbox, encoding: "utf8" });

  for (const nextOption of ["--mode", "-o"]) {
    const missing = run("--target", nextOption);
    assert.equal(missing.status, 1, missing.stderr);
    assert.match(missing.stderr, /missing value for --target.*\.\//);
    assert.equal(existsSync(join(sandbox, nextOption)), false);
  }
  for (const args of [[], ["--mode"], ["example"], ["example", "invalid"]]) {
    const incomplete = run("--plugin-enable", ...args);
    assert.equal(incomplete.status, 1);
    assert.match(incomplete.stderr, /--plugin-enable requires <name> <on\|off>/);
  }
  const missingSkills = run("--skills", "-o");
  assert.equal(missingSkills.status, 1, missingSkills.stderr);
  assert.match(missingSkills.stderr, /missing value for --skills/);

  const explicit = run("--target", "./--project");
  assert.equal(explicit.status, 0, explicit.stderr);
  assert.equal(existsSync(join(sandbox, "--project", ".dsh", "cannbot-plugin.json")), true);
});

function perfProjectFixture() {
  const sandbox = createSandbox("cannbot-perf-project-");
  const project = join(sandbox, "project");
  const repo = createDependencyRepository(sandbox, "sources", {
    "value.txt": "original\n", "install.sh": "#!/bin/bash\nexit 1\n",
  });
  const plugin = "ops-perf-optimize";
  const pluginDir = join(sandbox, plugin);
  mkdirSync(join(pluginDir, ".claude-plugin"), { recursive: true });
  mkdirSync(join(pluginDir, "skills", "demo"), { recursive: true });
  writeFileSync(join(pluginDir, ".claude-plugin/plugin.json"), JSON.stringify({ name: plugin, version: "1.0.0" }));
  writeFileSync(join(pluginDir, "skills/demo/SKILL.md"), "---\nname: demo\ndescription: fixture\n---\n");
  writeFileSync(join(pluginDir, "plugin-install.json"), JSON.stringify({
    dependencies: [
      { name: "samples", repository: repo, shared: true, required: true, expose: "samples" },
      { name: "cannbot-knowledge", repository: repo, shared: true, required: true },
    ],
  }));
  function install(name, env = {}, run = spawnSync) {
    const target = join(project, "workspace", name);
    mkdirSync(target, { recursive: true });
    const result = run(process.execPath,
      [cli, "install", plugin, "--tool", "dsh", "--target", target, "--plugin-dir", pluginDir], {
        cwd: target, encoding: "utf8", timeout: 30000,
        env: {
          ...process.env, HOME: join(sandbox, "home"), GIT_ALLOW_PROTOCOL: "file",
          CANNBOT_PROJECT_ROOT: project, CANNBOT_SKIP_DEPENDENCY_REPOS: "0", ...env,
        },
      });
    if (run === spawn) return result;
    return { ...result, target, knowledge: join(target, ".cannbot/dependencies", plugin, "cannbot-knowledge") };
  }
  return { repo, project, install };
}

test("ops perf workers share pinned checkouts, not writable knowledge indexes", () => {
  const { repo, project, install } = perfProjectFixture();
  const a = install("first");
  assert.equal(a.status, 0, a.stderr || a.stdout);
  const b = install("second");
  assert.equal(b.status, 0, b.stderr || b.stdout);
  const version = realpathSync(join(a.target, "samples"));
  assert.equal(version, realpathSync(join(b.target, "samples")));
  assert.ok(version.startsWith(join(project, ".cannbot/dependencies/ops-perf-optimize/.shared/samples")));
  assert.equal(basename(version), "rev-" + dependencyRefGit(repo, "rev-parse", "HEAD"));
  if (process.platform !== "win32") assert.equal(lstatSync(join(version, "value.txt")).mode & 0o222, 0);
  assert.notEqual(realpathSync(a.knowledge), realpathSync(b.knowledge));
  writeFileSync(join(a.knowledge, "runtime"), "private");
  assert.equal(existsSync(join(b.knowledge, "runtime")), false);
  writeFileSync(join(repo, "value.txt"), "new\n");
  dependencyRefGit(repo, "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-qam", "new");
  const c = install("third", { CANNBOT_SKIP_KNOWLEDGE_INDEX: "1" });
  assert.equal(c.status, 0, c.stderr || c.stdout);
  assert.equal(lstatSync(c.knowledge).isSymbolicLink(), true);
  assert.notEqual(realpathSync(join(c.target, "samples")), version);
  assert.equal(readFileSync(join(a.target, "samples/value.txt"), "utf8"), "original\n");
  assert.equal(readFileSync(join(c.target, "samples/value.txt"), "utf8"), "new\n");
});

test("ops perf project cache is optional and verifies origin and revision", () => {
  const { project, install } = perfProjectFixture();
  const local = install("local", { CANNBOT_PROJECT_ROOT: "", CANNBOT_SKIP_KNOWLEDGE_INDEX: "1" });
  assert.equal(local.status, 0, local.stderr || local.stdout);
  assert.ok(realpathSync(join(local.target, "samples")).startsWith(local.target));
  const first = install("first");
  assert.equal(first.status, 0, first.stderr || first.stdout);
  const rev = realpathSync(join(first.target, "samples"));
  dependencyRefGit(rev, "remote", "set-url", "origin", "wrong-repository");
  const corrupt = install("second");
  assert.notEqual(corrupt.status, 0);
  assert.match(corrupt.stderr, /inconsistent shared revision/);
  const outside = install("outside", { CANNBOT_PROJECT_ROOT: join(project, "workspace", "local") });
  assert.notEqual(outside.status, 0);
  assert.match(outside.stderr, /must contain the installation target/);
});

test("ops perf project cache rejects an escaped target before creating dependencies", () => {
  const { project, install } = perfProjectFixture();
  const outside = join(dirname(project), "outside");
  mkdirSync(outside);
  mkdirSync(join(project, "workspace"), { recursive: true });
  symlinkSync(outside, join(project, "workspace", "alias"), "dir");
  const result = install("alias");
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /must contain the installation target/);
  assert.equal(existsSync(join(outside, ".cannbot/dependencies")), false);
  assert.equal(existsSync(join(project, ".cannbot")), false);
});

test("ops perf concurrent workers publish one checkout and keep knowledge private", async () => {
  const { project, install } = perfProjectFixture();
  const workers = ["left", "right"];
  await Promise.all(workers.map((name) => new Promise((done, reject) => {
    const child = install(name, {}, spawn);
    let stderr = "";
    child.stderr.on("data", (chunk) => { stderr += chunk; });
    child.on("error", reject);
    child.on("close", (code) => code === 0 ? done() : reject(new Error(stderr)));
  })));
  const paths = (dependency) => workers.map((name) =>
    realpathSync(join(project, "workspace", name, ".cannbot/dependencies/ops-perf-optimize", dependency)));
  assert.equal(new Set(paths("samples")).size, 1);
  assert.equal(new Set(paths("cannbot-knowledge")).size, 2);
});

test("ops-perf-optimize concurrent Codex installs share a complete native marketplace", async () => {
  const root = createSandbox("cannbot-native-parallel-");
  const home = join(root, "home");
  const runs = Array.from({ length: 4 }, (_, index) => new Promise((resolveRun, reject) => {
    const target = join(root, String(index));
    const child = spawn(process.execPath, [
      cli, "install", "ops-perf-optimize", "--tool", "codex", "--target", target,
      "--source", repositoryRoot, "--skills", join(repositoryRoot, "vendor/cannbot-skills"),
    ], {
      env: { ...process.env, HOME: home, CANNBOT_SKIP_CODEX_PLUGIN_ADD: "1", CANNBOT_SKIP_OPMODEL_INSTALL: "1" },
      stdio: ["ignore", "ignore", "pipe"],
    });
    let stderr = "";
    child.stderr.on("data", (chunk) => { stderr += chunk; });
    child.once("error", reject);
    child.once("close", (code) => resolveRun({ code, stderr, target }));
  }));
  for (const { code, stderr, target } of await Promise.all(runs)) {
    assert.equal(code, 0, stderr);
    const local = join(target, ".agents/skills");
    const native = join(home, "plugins/ops-perf-optimize/skills");
    for (const skill of readdirSync(native)) {
      assert.ok(existsSync(join(local, skill, "SKILL.md")), skill);
      assert.ok(existsSync(join(native, skill, "SKILL.md")), skill);
    }
    assert.ok(existsSync(join(native, "ops-perf-optimize-workflow/SKILL.md")));
  }
  const market = JSON.parse(readFileSync(join(home, ".agents/plugins/marketplace.json")));
  assert.equal(market.plugins.filter(p => p.name === "ops-perf-optimize").length, 1);
});
