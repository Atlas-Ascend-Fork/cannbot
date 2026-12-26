// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

/// <reference types="node" />
import { readFileSync, readdirSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

// 控制台自有端点全部走 /api/v1；插件贡献的路由不在 /api 命名空间下，
// 旧 /api 前缀不再有任何豁免。
// 递归收集目录下的源码文件
function collectSourceFiles(dir: string, files: string[] = []): string[] {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name)
    if (entry.isDirectory()) collectSourceFiles(full, files)
    else if (/\.(ts|vue)$/.test(entry.name)) files.push(full)
  }
  return files
}

// 提取字符串/模板字面量中以 /api/ 开头的请求路径
function extractQuotedApiPaths(source: string): string[] {
  return [...source.matchAll(/["'`](\/api\/[^"'`\s]*)["'`]/g)].map(m => m[1])
}

// 提取正则字面量中转义斜杠形式的路径（如 /\/api\/...）
function extractRegexApiPaths(source: string): string[] {
  return [...source.matchAll(/\\\/api\\\/[^"'`\s(]*/g)]
    .map(m => m[0].replace(/\\\//g, '/').replace(/\$$/, ''))
}

describe('API 前缀', () => {
  it('路径提取覆盖字符串与正则两种写法', () => {
    const source = [
      "request('/api/v1/config')",
      'route(/\\/api\\/v1\\/sessions\\/\\d+(?:\\?.*)?$/, async (route) => {})',
    ].join('\n')
    expect(extractQuotedApiPaths(source)).toEqual(['/api/v1/config'])
    expect(extractRegexApiPaths(source)).toEqual(['/api/v1/sessions/\\d+'])
  })

  it('自有端点全部使用 /api/v1', () => {
    const frontendRoot = join(dirname(fileURLToPath(import.meta.url)), '../..')
    const guardFile = fileURLToPath(import.meta.url)
    const offenders: string[] = []
    for (const dir of ['src']) {
      for (const file of collectSourceFiles(join(frontendRoot, dir))) {
        if (file === guardFile) continue
        const source = readFileSync(file, 'utf8')
        for (const path of [...extractQuotedApiPaths(source), ...extractRegexApiPaths(source)]) {
          if (path.startsWith('/api/v1/')) continue
          offenders.push(`${file}: ${path}`)
        }
      }
    }
    expect(offenders).toEqual([])
  })
})
