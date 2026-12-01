// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { createManager } from './manager.js'
import { registerWebGuests } from './web-guest.js'
import { createRouter, registerRoutes } from './routes.js'
import { connectLocalModels } from '../model-relay/client.mjs'
import { registeredCustomProviders } from '../model-relay/wire.mjs'

// Optional services are scoped so Linux workbench/Skills remain usable even
// where desktop credentials or the authenticated Fetch channel are absent.
export function registerRemote(ctx, config = {}) {
  let credentials
  ctx.inject(['credentials'], scoped => { credentials = scoped.credentials; scoped.effect(() => () => { credentials = undefined }) })
  let models
  ctx.inject(['llm'], scoped => scoped.effect(() => {
    const scope = new AbortController()
    models = {
      available: () => registeredCustomProviders(scoped.llm).length > 0,
      open: options => connectLocalModels({ ...options, llm: scoped.llm,
        signal: AbortSignal.any([options.signal, scope.signal]),
        onCatalogChange: refresh => scoped.on('llm/adapters-updated', refresh),
      }),
    }
    return () => { models = undefined; scope.abort() }
  }))
  const manager = createManager({ config, readLocalRecord: key => credentials?.readRecord?.(key), getLocalModels: () => models })
  ctx.inject(['connection'], scoped => { registerRoutes(scoped, createRouter({ manager })); registerWebGuests(scoped, manager) })
  ctx.effect(() => () => manager.tunnel.stopAll())
  return manager
}
