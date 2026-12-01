// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { once } from 'node:events'

export const path = '/api/cannbot-dsh/local-models'
export const protocol = 'cannbot-model-relay-v1'
export const maxCalls = 8
const maxFrame = 16 * 1024 * 1024

/** NDJSON over one authenticated, full-duplex HTTP/1.1 exchange inside SSH. */
export async function* frames(input) {
  let pieces = [], length = 0
  for await (const chunk of input) {
    let start = 0
    while (start < chunk.length) {
      const end = chunk.indexOf(10, start)
      const part = chunk.subarray(start, end < 0 ? chunk.length : end)
      length += part.length
      if (length > maxFrame) throw new Error('模型转发消息过大。')
      pieces.push(part)
      if (end < 0) break
      yield JSON.parse(Buffer.concat(pieces, length).toString('utf8'))
      length = 0; pieces = []; start = end + 1
    }
  }
  if (length) throw new Error('模型转发连接中断。')
}

export async function send(output, frame, signal) {
  signal.throwIfAborted()
  const line = Buffer.from(JSON.stringify(frame) + '\n')
  if (line.length > maxFrame) throw new Error('模型转发消息过大。')
  if (!output.write(line)) await once(output, 'drain', { signal })
}

export function registeredCustomProviders(llm) {
  if (typeof llm?.listConfigurableProviders !== 'function' || typeof llm.resolveModelInfo !== 'function') return []
  const live = new Set(llm.listProviders().map(item => item.id))
  return llm.listConfigurableProviders().filter(item => item.settingsNs === 'llm-pi-ai' && item.declared === true && live.has(item.provider))
}

export async function describeProviders(llm, signal, approved) {
  const groups = await Promise.allSettled(registeredCustomProviders(llm).filter(item => approved.has(item.provider)).map(async ({ provider, displayName }) => {
    const models = await Promise.all((await llm.listModels(provider)).map(async ({ id }) => {
      const { name, description, context, defaultMaxTokens, reasoning, systemPromptUpdate } = await llm.resolveModelInfo(provider, id, signal)
      // Remote attachments belong to the remote DSH store. Let that host project them to text.
      return { id, name, description, context, defaultMaxTokens, reasoning, systemPromptUpdate, inputModalities: ['text'] }
    }))
    return { provider, name: displayName, models }
  }))
  signal.throwIfAborted()
  return groups.flatMap(result => result.status === 'fulfilled' && result.value.models.length ? [result.value] : [])
}

// The client invokes only the model runtime. Tool schemas and results are prompt data.
// Never hand desktop attachment IDs, session IDs or transport options to that runtime.
export function modelRequest(input, route, model) {
  const allowedBlocks = ['text', 'reasoning', 'tool-call', 'tool-addition', 'tool-removal']
  if (!Array.isArray(input.messages) || !input.messages.every(m => Array.isArray(m?.content) && m.content.every(b => allowedBlocks.includes(b?.type)))) {
    throw new Error('该请求包含不支持的模型输入。')
  }
  const { messages, system, tools, toolHistory, temperature, maxTokens, stop, reasoningEffort, purpose } = input
  return { provider: route, model, messages, system, tools, toolHistory, temperature, maxTokens, stop, reasoningEffort, purpose }
}
