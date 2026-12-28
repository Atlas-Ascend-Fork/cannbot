// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import * as host from '@deepseek-ai/dsh-client-ui-slots'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

// 0.2 exports SlotCore at the package root. On 0.4 only the browser bundle exports it.
function loadSlots(): typeof host {
  if ('SlotCore' in host) return host
  const sdk = process.env.DSH_TEST_SDK_MODULES || fileURLToPath(new URL('../../node_modules/', import.meta.url))
  const source = readFileSync(resolve(sdk, '@deepseek-ai/dsh-client-ui-slots/lib/client.js'), 'utf8')
  let slots: typeof host | undefined
  new Function('window', source)({ __ModuleLoader__: {
    load(entry: { factory(): typeof host }) { slots = entry.factory() },
  } })
  if (!slots) throw new Error('DSH did not register its client slot module')
  return slots
}

export const slotCore = loadSlots()
