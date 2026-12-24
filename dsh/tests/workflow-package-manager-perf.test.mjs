// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { ContentManager } from '../plugin/backend/content-manager.ts'

const SCOPE = '@cannbot-plugin/workflow-'
const CATALOG = '@cannbot-plugin/workflow-catalog'
const REGISTRY = 'https://registry.npmjs.org/'
const MIRROR = 'https://registry.npmmirror.com/'

function createFixture(ids) {
  const root = mkdtempSync(join(tmpdir(), 'cannbot-wpm-perf-'))
  const cache = join(root, 'cache')
  mkdirSync(cache, { recursive: true })
  const entries = ids.map(id => ({ id, title: id, package: SCOPE + id, default: true }))
  const defaults = join(root, 'defaults.json')
  writeFileSync(defaults, JSON.stringify({ workflows: entries }))
  const records = {}
  for (const id of ids) {
    const dir = join(cache, 'packages', id, '1.0.0-dependency-test')
    const skillDir = join(dir, 'resources', 'skills', id)
    mkdirSync(skillDir, { recursive: true })
    writeFileSync(join(dir, 'package.json'), JSON.stringify({
      name: SCOPE + id,
      version: '1.0.0',
      cannbotWorkflow: { schemaVersion: 1, id },
    }))
    writeFileSync(join(dir, 'workflow.json'), JSON.stringify({
      schemaVersion: 1,
      id,
      title: id,
      version: '1.0.0',
      initialization: { kind: 'skill-native' },
      skills: [{ name: id, path: `skills/${id}/SKILL.md`, hash: '0'.repeat(64), entry: true }],
    }))
    writeFileSync(join(skillDir, 'SKILL.md'), `---\nname: ${id}\ndescription: fixture\n---\n`)
    records[id] = {
      id,
      package: SCOPE + id,
      version: '1.0.0',
      integrity: `dependency:${id}`,
      directory: `packages/${id}/1.0.0-dependency-test`,
      installedAt: new Date(0).toISOString(),
      dependency: true,
    }
  }
  const active = { schemaVersion: 1, catalogVersion: '1.0.0', entries, records, history: {}, pinned: [] }
  writeFileSync(join(cache, 'active.json'), JSON.stringify(active))
  return { root, cache, defaults, entries, active, cleanup: () => rmSync(root, { recursive: true, force: true }) }
}

test('check() fetches workflow manifests concurrently with bounded fan-out and isolates failures', async () => {
  const ids = ['wf-1', 'wf-2', 'wf-3', 'wf-4', 'wf-5', 'wf-6']
  const f = createFixture(ids)
  try {
    let inFlight = 0
    let maxInFlight = 0
    const delayMs = 80
    const manager = new ContentManager(f.defaults, f.cache, {
      async manifest(spec) {
        if (spec === `${CATALOG}@latest`) {
          return {
            name: CATALOG,
            version: '1.0.1',
            dist: { integrity: '', tarball: '' },
            cannbotWorkflowCatalog: { schemaVersion: 1, workflows: f.entries },
          }
        }
        inFlight++
        maxInFlight = Math.max(maxInFlight, inFlight)
        try {
          await new Promise(resolve => setTimeout(resolve, delayMs))
          const id = spec.slice(SCOPE.length, spec.lastIndexOf('@'))
          if (id === 'wf-4') throw new Error('manifest unavailable')
          return {
            name: SCOPE + id,
            version: '1.2.0',
            dist: {
              integrity: 'sha512-dGVzdA==',
              tarball: `${REGISTRY}${SCOPE}${id}/-/${id}-1.2.0.tgz`,
            },
            cannbotWorkflow: { schemaVersion: 1, id },
          }
        } finally {
          inFlight--
        }
      },
      async extract() { throw new Error('Unexpected extract') },
    })

    const started = performance.now()
    await manager.check()
    const elapsed = performance.now() - started

    assert.ok(maxInFlight > 1, `expected concurrent manifest checks, got maxInFlight=${maxInFlight}`)
    assert.ok(maxInFlight <= 4, `expected bounded concurrency <= 4, got maxInFlight=${maxInFlight}`)
    assert.ok(elapsed < ids.length * delayMs * 0.75, `expected faster than serial, elapsed=${elapsed.toFixed(1)}ms`)

    const rows = manager.getStatus().workflows
    assert.equal(rows.length, ids.length)
    for (const row of rows) {
      if (row.id === 'wf-4') {
        assert.equal(row.latest, undefined)
        assert.match(row.error ?? '', /manifest unavailable/)
      } else {
        assert.equal(row.latest, '1.2.0')
        assert.equal(row.error, undefined)
      }
    }
  } finally {
    f.cleanup()
  }
})

test('save() builds the catalog once and reload() keeps the valid snapshot on corrupt index', async () => {
  const ids = ['wf-a', 'wf-b', 'wf-c']
  const f = createFixture(ids)
  try {
    const manager = new ContentManager(f.defaults, f.cache, {
      async manifest(spec) {
        if (spec === `${CATALOG}@latest`) {
          return {
            name: CATALOG,
            version: '1.0.2',
            dist: { integrity: '', tarball: '' },
            cannbotWorkflowCatalog: { schemaVersion: 1, workflows: f.entries },
          }
        }
        const id = spec.slice(SCOPE.length, spec.lastIndexOf('@'))
        return {
          name: SCOPE + id,
          version: '1.0.0',
          dist: {
            integrity: 'sha512-dGVzdA==',
            tarball: `${REGISTRY}${SCOPE}${id}/-/${id}-1.0.0.tgz`,
          },
          cannbotWorkflow: { schemaVersion: 1, id },
        }
      },
      async extract() { throw new Error('Unexpected extract') },
    })

    let builds = 0
    const origBuild = manager.buildCatalog.bind(manager)
    manager.buildCatalog = index => {
      builds++
      return origBuild(index)
    }

    await manager.check()
    assert.equal(builds, 1)
    assert.equal(manager.getStatus().catalogVersion, '1.0.2')

    const beforeRevision = manager.getSource().revision
    assert.equal(builds, 1, 'getSource() must reuse the saved stamp without rebuilding')

    writeFileSync(join(f.cache, 'active.json'), JSON.stringify({ ...f.active, catalogVersion: '9.9.9', entries: [{ id: 'bad' }] }))
    const afterCorrupt = manager.getSource().revision
    assert.equal(afterCorrupt, beforeRevision)
    assert.equal(JSON.parse(readFileSync(join(f.cache, 'active.json'), 'utf8')).catalogVersion, '9.9.9')
  } finally {
    f.cleanup()
  }
})

test('check() supports concurrent fallback to the mirror registry', async () => {
  const ids = ['wf-m1', 'wf-m2', 'wf-m3']
  const f = createFixture(ids)
  try {
    const manager = new ContentManager(f.defaults, f.cache, {
      async manifest(spec, options) {
        if (options.registry === REGISTRY) throw new Error('primary timeout')
        assert.equal(options.registry, MIRROR)
        if (spec === `${CATALOG}@latest`) {
          return {
            name: CATALOG,
            version: '1.0.1',
            dist: { integrity: '', tarball: '' },
            cannbotWorkflowCatalog: { schemaVersion: 1, workflows: f.entries },
          }
        }
        const id = spec.slice(SCOPE.length, spec.lastIndexOf('@'))
        return {
          name: SCOPE + id,
          version: '1.1.0',
          dist: {
            integrity: 'sha512-dGVzdA==',
            tarball: `${MIRROR}${SCOPE}${id}/-/${id}-1.1.0.tgz`,
          },
          cannbotWorkflow: { schemaVersion: 1, id },
        }
      },
      async extract() { throw new Error('Unexpected extract') },
    })

    await manager.check()
    const rows = manager.getStatus().workflows
    assert.ok(rows.every(row => row.latest === '1.1.0' && !row.error))
  } finally {
    f.cleanup()
  }
})
