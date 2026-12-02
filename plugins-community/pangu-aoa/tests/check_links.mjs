// -----------------------------------------------------------------------------------------------------------
// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.
// -----------------------------------------------------------------------------------------------------------

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const files = [];
let checked = 0;
const missing = [];

function walk(directory) {
  for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
    if (entry.name === '.git' || entry.name === 'node_modules') continue;
    const file = path.join(directory, entry.name);
    if (entry.isDirectory()) walk(file);
    else if (entry.name.endsWith('.md')) files.push(file);
  }
}

function slug(text) {
  return text
    .trim()
    .toLowerCase()
    .replace(/[^\w\u4e00-\u9fff\s-]/g, '')
    .replace(/ +/g, '-');
}

const anchors = new Map();
function collect(file) {
  const text = fs.readFileSync(file, 'utf8').replace(/\r\n/g, '\n');
  const set = new Set();
  for (const match of text.matchAll(/^#{1,6}\s+(.+)$/gm)) set.add(slug(match[1]));
  for (const match of text.matchAll(/<a\s+(?:id|name)=["']([^"']+)["']/gi)) set.add(match[1]);
  for (const match of text.matchAll(/\{#([^}]+)\}/g)) set.add(match[1]);
  anchors.set(path.resolve(file), set);
}

function check(file) {
  const text = fs.readFileSync(file, 'utf8').replace(/\r\n/g, '\n');
  for (const match of text.matchAll(/!?\[[^\]]*\]\(([^)\s]+)(?:\s+"[^"]*")?\)/g)) {
    const target = match[1];
    if (/^(https?:|mailto:|<)/.test(target)) continue;
    const [filePart, rawFragment] = target.split('#');
    const fragment = rawFragment ? decodeURIComponent(rawFragment) : '';
    const resolved = path.resolve(path.dirname(file), filePart || path.basename(file));
    checked++;
    if (!fs.existsSync(resolved)) {
      missing.push(`${path.relative(root, file).split(path.sep).join('/')} -> ${target}`);
      continue;
    }
    if (fragment && anchors.has(resolved) && !anchors.get(resolved).has(fragment)) {
      missing.push(`${path.relative(root, file).split(path.sep).join('/')} -> ${target}`);
    }
  }
}

walk(path.join(root, 'skills'));
for (const name of ['README.md', 'quickstart.md', 'AGENTS.md']) {
  const file = path.join(root, name);
  if (fs.existsSync(file)) files.push(file);
}
for (const file of files) collect(file);
for (const file of files) check(file);

console.log(JSON.stringify({ checked, missing: missing.length }));
for (const entry of missing) console.log(entry);
process.exitCode = missing.length ? 1 : 0;
