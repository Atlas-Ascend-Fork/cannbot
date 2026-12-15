// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// Licensed under the CANN Open Software License Agreement Version 2.0.
import { existsSync, mkdirSync, readdirSync, realpathSync, symlinkSync } from "node:fs";
import { isAbsolute, join, relative, sep } from "node:path";
import { pathToFileURL } from "node:url";

export function linkDshKnowledgeSkills(target, root) {
  const project = realpathSync(target);
  const canonical = join(project, ".agents", "skills");
  const checkout = join(root, ".agents", "skills");
  const config = join(project, ".dsh");
  const skills = join(config, "skills");
  for (const directory of [config, skills]) {
    mkdirSync(directory, { recursive: true });
    const path = relative(project, realpathSync(directory));
    if (!path || isAbsolute(path) || path === ".." || path.startsWith(`..${sep}`)) {
      throw new Error(`DSH Skill directory escapes the project: ${directory}`);
    }
  }
  for (const name of readdirSync(checkout)) {
    const source = join(canonical, name);
    const sourceSkill = join(source, "SKILL.md");
    const checkoutSkill = join(checkout, name, "SKILL.md");
    if (!existsSync(sourceSkill) || !existsSync(checkoutSkill)
        || realpathSync(sourceSkill) !== realpathSync(checkoutSkill)) continue;
    const destination = join(skills, name);
    const link = process.platform === "win32" ? source : relative(realpathSync(skills), source);
    try {
      symlinkSync(link, destination, process.platform === "win32" ? "junction" : "dir");
    } catch (error) {
      if (error.code !== "EEXIST") throw error;
    }
    if (!existsSync(destination) || realpathSync(destination) !== realpathSync(source)) {
      throw new Error(`DSH Skill path is already in use: ${destination}`);
    }
  }
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  try {
    linkDshKnowledgeSkills(process.argv[2], process.argv[3]);
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
