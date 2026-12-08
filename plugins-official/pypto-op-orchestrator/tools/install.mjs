// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// SPDX-License-Identifier: CANN-2.0

import { clearLine, cursorTo, emitKeypressEvents, moveCursor } from "node:readline";
import { initialize as installTensor, supportsTool } from "../tensor-mode/tools/install.mjs";
import { installMode } from "./install-mode.mjs";

const labels = { pro: "PyPTO Pro", tensor: "PyPTO Tensor" };

async function confirmMode(tool) {
  const input = process.stdin;
  const display = process.stderr;
  if (!input.isTTY || !display.isTTY) {
    return "pro";
  }
  const choices = supportsTool(tool) ? ["pro", "tensor"] : ["pro"];
  let selected = 0;
  function render(repaint = false) {
    const useCursor = process.env.TERM !== "dumb";
    if (repaint && useCursor) moveCursor(display, 0, -choices.length);
    for (const [index, mode] of choices.entries()) {
      if (useCursor) {
        cursorTo(display, 0);
        clearLine(display, 0);
      }
      display.write(`${index === selected ? "❯" : " "} ${labels[mode]}${index === 0 ? "（默认）" : ""}\n`);
    }
  }

  const previousRaw = Boolean(input.isRaw);
  let onKey;
  let cancel;
  const choice = new Promise((resolve) => {
    cancel = () => resolve(null);
    onKey = (_, key = {}) => {
      if (key.ctrl && (key.name === "c" || key.name === "d")) return cancel();
      if (key.name === "return" || key.name === "enter") return resolve(choices[selected]);
      if (choices.length > 1 && (key.name === "up" || key.name === "down")) {
        selected = (selected + (key.name === "up" ? -1 : 1) + choices.length) % choices.length;
        render(true);
      }
    };
  });
  display.write(choices.length > 1
    ? "选择 PyPTO 工作流，↑/↓ 切换，回车确认，Ctrl+C 取消。\n"
    : "选择 PyPTO 工作流，回车确认，Ctrl+C 取消。\n");
  render();
  emitKeypressEvents(input);
  input.on("keypress", onKey);
  input.once("end", cancel);
  process.once("SIGINT", cancel);
  process.once("SIGTERM", cancel);
  try {
    input.setRawMode(true);
    input.resume();
    const mode = await choice;
    if (mode === null) {
      display.write("已取消安装。\n");
      process.exitCode = 130;
    }
    return mode;
  } finally {
    input.setRawMode(previousRaw);
    input.pause();
    input.removeListener("keypress", onKey);
    input.removeListener("end", cancel);
    process.removeListener("SIGINT", cancel);
    process.removeListener("SIGTERM", cancel);
  }
}

export async function initialize(context) {
  const { options } = context;
  const { mode: requested, ...selected } = options;
  const mode = requested ?? process.env.CANNBOT_PYPTO_MODE ?? await confirmMode(options.tool);
  if (mode === null) return;
  if (mode === "tensor") {
    return installTensor({ options: selected, install: (next) => installMode(context, "tensor", next) });
  }
  if (mode !== "pro") throw new Error("--mode requires pro or tensor");
  console.log("正在安装 PyPTO Pro 工作流");
  return installMode(context, "pro", selected);
}
