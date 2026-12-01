// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import test from 'node:test'
import assert from 'node:assert/strict'
import { createServer, request } from 'node:http'
import { once } from 'node:events'
import { connectLocalModels } from '../../plugin/backend/model-relay/client.mjs'
import { createRelayHandler } from '../../plugin/backend/model-relay/server.mjs'
import { describeProviders, modelRequest, path, protocol } from '../../plugin/backend/model-relay/wire.mjs'

test('one unavailable custom provider cannot hide another from the remote model menu', async () => {
  const declared = ['ready', 'unavailable'].map(provider => ({
    provider, displayName: provider, settingsNs: 'llm-pi-ai', declared: true,
  }))
  const llm = {
    listProviders: () => declared.map(row => ({ id: row.provider })),
    listConfigurableProviders: () => declared,
    async listModels(provider) {
      if (provider === 'unavailable') throw Error('invalid profile')
      return [{ id: 'working-model' }]
    },
    async resolveModelInfo() { return { name: 'Working model' } },
  }
  const groups = await describeProviders(llm, new AbortController().signal, new Set(['ready', 'unavailable']))
  assert.deepEqual(groups.map(group => group.provider), ['ready'])
})

test('only forwards declared desktop models, streams tools, and removes them when the SSH lifetime ends', { timeout: 15000 }, async t => {
  const lifecycle = new AbortController(), shutdown = new AbortController()
  const routes = new Map([['native', {}]])
  const received = [], provider = 'local-gateway', key = 'test-key-never-sent'
  let models = ['code-model'], refresh, aborted = false, released = 0
  const configured = [{ provider, displayName: 'My gateway', settingsNs: 'llm-pi-ai', declared: true }]
  const desktop = {
    listProviders: () => [...configured, { provider: 'other' }].map(row => ({ id: row.provider })),
    listConfigurableProviders: () => [...configured, { provider: 'other', settingsNs: 'llm-pi-ai', declared: false }],
    listModels: async () => models.map(id => ({ id })),
    resolveModelInfo: async (_provider, id) => ({ name: id, context: { contextWindow: 32000 }, apiKey: key }),
    async *stream(input) {
      received.push(input)
      if (input.system === 'wait') {
        await once(input.signal, 'abort'); aborted = true
        return
      }
      if (input.system === 'fail') throw Error(key)
      yield { type: 'text-delta', index: 0, text: 'hello' }
      yield { type: 'tool-call-delta', index: 1, id: 't1', name: 'remote_tool', argumentsDelta: '{}' }
      yield { type: 'finish', reason: { kind: 'tool-calls' } }
    },
  }
  const linux = { registerAdapter(ids, adapter) {
    let owned = []
    const clear = () => { for (const id of owned) routes.delete(id) }
    const replace = keys => { clear(); owned = keys; for (const id of keys) routes.set(id, adapter) }
    replace(ids); return Object.assign(clear, { replace })
  } }
  const host = createServer((req, res) => {
    if (req.url !== '/?token=fixture-ticket') return res.writeHead(401).end()
    res.writeHead(303, { 'set-cookie': 'fixture=session; HttpOnly', location: '/' }).end()
  })
  const handle = createRelayHandler(linux, class {}, { admitConnection(req) {
    return req.headers.cookie === 'fixture=session' ? { release: async () => { released++ } } : { rejection: 401 }
  } }, shutdown.signal)
  host.on('upgrade', handle)
  host.listen(0, '127.0.0.1')
  await once(host, 'listening')
  const localPort = host.address().port
  t.after(() => { lifecycle.abort(); shutdown.abort(); host.closeAllConnections(); host.close() })
  for (const headers of [{}, { origin: 'http://other.invalid', cookie: 'fixture=session' }]) {
    const req = request({ host: '127.0.0.1', port: localPort, path, headers: { connection: 'upgrade', upgrade: protocol, ...headers } })
    const ready = once(req, 'response'); req.end()
    const [response] = await ready; assert.ok([401,403].includes(response.statusCode)); response.resume()
  }
  const open = () => connectLocalModels({ llm: desktop, localPort, token: 'fixture-ticket', clientId: 'a'.repeat(20), signal: lifecycle.signal,
    onCatalogChange(fn) { refresh=fn; return () => { refresh=undefined } } })
  const relay = await open()
  const route = [...routes.keys()].find(id => id.endsWith(provider))
  const adapter = routes.get(route)
  assert.equal(routes.size, 2)
  assert.equal(adapter.providerInfo(route).name, 'My gateway（本机）')
  const info=await adapter.resolveModel(route, 'code-model'); assert.equal(info.context.contextWindow,32000)
  assert.equal(JSON.stringify(info).includes(key),false)
  const options = { provider: route, model: 'code-model', system: 'greet', messages: [{role:'user',content:[{type:'text',text:'hello'}]}], tools:[{name:'remote_tool',description:'remote',parameters:{}}] }
  const output = await Array.fromAsync(adapter.stream(options))
  assert.deepEqual(output.map(c=>c.type),['text-delta','tool-call-delta','finish'])
  assert.equal(received[0].provider,provider); assert.deepEqual(received[0].tools, options.tools)
  assert.equal(JSON.stringify(await Array.fromAsync(adapter.stream({...options,system:'fail'}))).includes(key),false)
  assert.throws(()=>modelRequest({...options,messages:[{role:'user',content:[{type:'image',attachment:{}}]}]},provider,'code-model'))
  models = ['code-model','new-model']
  configured.push({ provider:'added-after-consent',settingsNs:'llm-pi-ai',declared:true,displayName:'Other' })
  await refresh()
  await t.waitFor(async()=> (await adapter.listModels(route)).length===2)
  assert.equal(routes.size,2)
  const controller = new AbortController()
  const hanging = Array.fromAsync(adapter.stream({...options,system:'wait',signal:controller.signal})).catch(()=>{})
  await t.waitFor(()=>received.at(-1)?.system==='wait')
  controller.abort()
  await hanging; await t.waitFor(()=>aborted)
  aborted=false
  const active=Array.fromAsync(adapter.stream({...options,system:'wait'})).catch(()=>{})
  await t.waitFor(()=>received.filter(r=>r.system==='wait').length===2)
  lifecycle.abort()
  await Promise.allSettled([relay.completion,active])
  await t.waitFor(()=>aborted&&released===1)
  assert.deepEqual([...routes.keys()],['native'])
})
