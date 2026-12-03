// Copyright (c) 2026 CANNBot contributors
// SPDX-License-Identifier: MIT

// Build the plugin, its prerequisite, and the companion used by isolation tests.
import { resolve, join } from "node:path";
import { assemblePlugins } from "../../../../script/lib/plugin-bundle.js";

const repository = resolve(import.meta.dirname, "../../../..");
assemblePlugins(repository, join(repository, "script/dist"), [
  "ops-direct-invoke",
  "ops-perf-optimize",
  "model-infer-optimize",
]);
