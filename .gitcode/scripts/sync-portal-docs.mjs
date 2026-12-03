// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { existsSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseYamlLite } from './lib/portal-yaml.mjs';

const root = fileURLToPath(new URL('../../', import.meta.url));
const portal = join(root, '.gitcode/portal');
const home = name => parseYamlLite(readFileSync(join(portal, 'home', name), 'utf8'));
const cards = home('workflows.yaml').cards;
const aliases = home('workflow-aliases.yaml');
const plugins = readdirSync(join(root, 'plugins-official'), { withFileTypes: true })
  .filter(entry => entry.isDirectory()).map(entry => entry.name).sort();
const ids = new Set([...cards.map(card => card.id), ...plugins]);
const pages = [
  { id: 'cannbot-install', source: 'dsh/INSTALL.md' },
  { id: 'dsh-plugin-install', source: 'dsh/USAGE.md' },
  { id: 'index', source: 'script/docs/cannbot-workflows.md' },
];
for (const id of ids) {
  if (!plugins.includes(id)) continue;
  const dir = 'plugins-official/' + id;
  const files = readdirSync(join(root, dir));
  const name = files.find(file => file.toLowerCase() === 'quickstart.md') ?? 'README.md';
  pages.push({ id, title: aliases[id] ?? id, source: dir + '/' + name });
}

const header = `# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

# 由 .gitcode/scripts/sync-portal-docs.mjs 生成。
`;
const sources = [header];
const sidebar = [header, "'/docs/':"];
for (const { id, title, source } of pages) {
  if (!existsSync(join(root, source))) throw Error('缺少文档原文 ' + source);
  sources.push('workflows/' + id + ': ' + source);
  if (title) sidebar.push('  - text: ' + JSON.stringify(title), '    link: /docs/workflows/' + id + '.html');
}
writeFileSync(join(portal, 'docs/guide-sources.yaml'), sources.join('\n') + '\n');
writeFileSync(join(portal, 'sidebar.yaml'), sidebar.join('\n') + '\n');
