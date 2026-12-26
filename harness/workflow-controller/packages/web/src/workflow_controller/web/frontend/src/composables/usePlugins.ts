// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

import { ref } from 'vue'
import type { PluginInfo } from '../types/api'

// Singleton plugin-list state (shared across all components). Fetched once on
// first use; refreshed when a plugin is toggled/installed. Generic core mechanism
// — not tied to any specific plugin.
const plugins = ref<PluginInfo[]>([])
const loaded = ref(false)
let inflight: Promise<void> | null = null

export function usePlugins() {
  async function loadPlugins() {
    if (inflight) return inflight
    inflight = (async () => {
      try {
        const r = await fetch('/api/v1/plugins')
        const d = await r.json()
        plugins.value = d.plugins || []
      } catch { plugins.value = [] }
      loaded.value = true
      inflight = null
    })()
    return inflight
  }

  // A plugin is "active" when it is loaded into the orchestrator (enabled in
  // config AND successfully installed). The /api/v1/plugins response only attaches
  // a `manifest` key to plugins present in orch.plugins, so its presence is the
  // reliable "loaded" signal (independent of the config `enabled` flag).
  function pluginLoaded(name: string): boolean {
    const entry = plugins.value.find(p => p.name === name)
    return !!entry && 'manifest' in entry
  }

  // Check if a plugin is enabled in config (regardless of loaded status).
  // The /api/v1/plugins response always includes `enabled` — works immediately
  // after Settings toggle without needing a reload.
  function pluginEnabled(name: string): boolean {
    if (!loaded.value) return false
    const entry = plugins.value.find(p => p.name === name)
    return !!entry && entry.enabled === true
  }

  return { plugins, loaded, loadPlugins, pluginLoaded, pluginEnabled }
}
