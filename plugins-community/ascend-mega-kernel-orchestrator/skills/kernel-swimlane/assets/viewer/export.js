/*
This program is free software, you can redistribute it and/or modify it under the terms and conditions of
CANN Open Software License Agreement Version 2.0 (the "License").
Please refer to the License for details. You may not use this file except in compliance with the License.
THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
See LICENSE in the root of the software repository for the full text of the License.
*/
// Snapshot only the vector primitives and presentation attributes. The execution model stays in the HTML.
const svgNS = 'http://www.w3.org/2000/svg';
function vectorElement(parent, tag, attrs = {}, content) {
  const el = document.createElementNS(svgNS, tag);
  for (const [name, value] of Object.entries(attrs)) el.setAttribute(name, String(value));
  if (content !== undefined) el.textContent = content;
  if (parent) parent.appendChild(el);
  return el;
}
function dagSelection() {
  return !!$('#dag .node[data-n="' + cur + '"]');
}
function exportScene(which) {
  const names = { L1: '总体计算 DAG', L2: '核间调度', L3: '核内流水' };
  const selectors = { L1: '#dag svg', L2: '#macro svg', L3: '#micro svg' };
  const keys = which === 'all' ? ['L1', 'L2', 'L3'] : [which];
  const charts = keys.map((k) => {
    const svg = $(selectors[k]);
    if (!svg || !svg.viewBox.baseVal.width) throw Error('图表尚未绘制');
    return { k, svg, box: svg.viewBox.baseVal };
  });
  const width = Math.ceil(Math.max(1550, ...charts.map((x) => x.box.width + 100)));
  const margin = 34,
    inner = width - 2 * margin,
    pad = 20,
    drawable = inner - pad * 2;
  const font = "'Segoe UI', 'Microsoft YaHei UI', 'PingFang SC', 'Noto Sans CJK SC', Arial, sans-serif";
  const root = vectorElement(null, 'svg', {
    'font-family': font,
    'font-size': 14,
    'text-rendering': 'geometricPrecision',
    role: 'img',
    'aria-labelledby': 'doc-title doc-description',
  });
  const title =
    clip(plan.title, 48) + '  ·  ' + (which === 'all' ? '三层执行计划' : names[which]) + '  ·  ' + revision;
  vectorElement(root, 'title', { id: 'doc-title' }, title);
  vectorElement(root, 'desc', { id: 'doc-description' }, plan.when + ' · ' + clockLabel + ' · 静态矢量图');
  const defs = vectorElement(root, 'defs');
  const rect = (x, y, w, h, fill, r = 0, extra = {}) =>
    vectorElement(root, 'rect', { x, y, width: w, height: h, rx: r, fill, ...extra });
  const textLine = (x, y, value, sz = 15, color = '#526b84', weight = 400, anchor = 'start') =>
    vectorElement(
      root,
      'text',
      { x, y, fill: color, 'font-size': sz, 'font-weight': weight, 'text-anchor': anchor },
      value
    );
  const bg = rect(0, 0, width, 1, '#eef3f8');
  rect(0, 0, width, 90, '#112741');
  rect(margin, 23, 5, 44, '#62dcc3', 2);
  textLine(margin + 21, 42, title, 25, '#ffffff', 680);
  textLine(margin + 21, 68, clip(template + '   /   ' + plan.when, 75), 15, '#ccdae8');
  textLine(width - margin, 41, clockLabel, 17, '#8fe4d5', 620, 'end');
  textLine(
    width - margin,
    67,
    (plan.schedule_contract?.coverage === 'partial' ? '样本跨度   ' : '执行跨度   ') +
      tm(maxTime - minTime),
    15,
    '#dce6f1',
    400,
    'end'
  );
  const rangeText = (range) => interval(...range);
  const tg = tensor ? tensors[tensor] : null;
  const dagNote = [
    phase < 0 ? '全部阶段' : stages[phase].label,
    tg
      ? tensor +
        '   ' +
        (tg.dtype || '') +
        '   ' +
        (Array.isArray(tg.shape) ? tg.shape.join(' × ') : (tg.shape ?? ''))
      : dagSelection()
        ? focusLabel() +
          '   /   ' +
          focusOps()
            .map((n) => op(n).op)
            .join(' + ')
        : null,
  ]
    .filter(Boolean)
    .join('     ·     ');
  const context = {
    L1: dagNote,
    L2: focusLabel() + (part ? '    ·    ' + rangeName(part) : '') + '    ·    ' + rangeText(range2),
    L3:
      core +
      '    ·    ' +
      focusLabel() +
      '    ·    ' +
      rangeText(range3) +
      (event && overlap(event, ...range3) ? '    ·    ' + event.id : ''),
  };
  let y = 110;
  const legend = (items, start) => {
    let x = margin + pad;
    for (const item of items) {
      rect(x, start - 12, 15, 15, item.color, 4);
      textLine(x + 23, start, clip(item.label, 8), 15, '#304966', 520);
      x += item.width || 149;
    }
  };
  if (which !== 'L3') {
    const cols = Math.max(1, Math.floor((width - 110) / 149));
    for (let i = 0; i < stages.length; i += cols) {
      legend(stages.slice(i, i + cols), y + 19);
      y += 38;
    }
  }
  for (const { k, svg, box: v } of charts) {
    const scale = drawable / v.width,
      h = Math.ceil(v.height * scale);
    const top = y + 64;
    rect(margin, y, inner, h + 84, '#fff', 14, { stroke: '#d4dfed' });
    rect(margin + pad, y + 16, 42, 30, '#dff5f0', 6);
    textLine(margin + pad + 21, y + 37, k, 16, '#007568', 700, 'middle');
    textLine(margin + pad + 55, y + 38, names[k], 21, '#18364f', 670);
    textLine(width - margin - pad, y + 37, clip(context[k], 70), 16, '#435e79', 510, 'end');
    rect(margin + pad, top - 8, drawable, 1, '#deE7f0');
    if (k === 'L1') rect(margin + pad, top, drawable, h, '#f8fbfe', 7);
    const clipId = 'viewport-' + k;
    const viewportClip = vectorElement(defs, 'clipPath', { id: clipId, clipPathUnits: 'userSpaceOnUse' });
    vectorElement(viewportClip, 'rect', { x: margin + pad, y: top, width: drawable, height: h });
    const layer = vectorElement(root, 'g', { id: k, 'clip-path': 'url(#' + clipId + ')' });
    vectorElement(layer, 'title', {}, names[k] + ' · ' + context[k]);
    // Keep the displayed viewBox origin when copying each layer.
    const scene = vectorElement(layer, 'g', {
      transform:
        'translate(' +
        (margin + pad) +
        ' ' +
        top +
        ') scale(' +
        scale +
        ') translate(' +
        -v.x +
        ' ' +
        -v.y +
        ')',
    });
    const clean = svg.cloneNode(true);
    clean
      .querySelectorAll('style,script,foreignObject,image,a,.brush,.cursor')
      .forEach((el) => el.remove());
    for (const el of clean.querySelectorAll('*')) {
      for (const at of [...el.attributes]) {
        if (/^(?:on|data-|aria-|class$|tabindex$|role$|style$|pointer-events$|href$)/i.test(at.name))
          el.removeAttribute(at.name);
      }
    }
    // Keep the local arrow markers and other referenced SVG definitions.
    for (const block of clean.querySelectorAll('defs')) {
      while (block.firstChild) defs.appendChild(block.firstChild);
      block.remove();
    }
    while (clean.firstChild) scene.appendChild(clean.firstChild);
    y += h + 102;
  }
  if (keys.includes('L3')) {
    legend(
      [
        {
          label: focused ? '选择 ' + opIds(focusOps()) : '全局视图',
          color: focused ? col(cur) : '#087c76',
          width: 175,
        },
        ...(focused ? [{ label: '其他运算（淡显）', color: '#c3d0df', width: 204 }] : []),
        { label: '同步事件', color: '#997533' },
      ],
      y + 13
    );
  } else if (which === 'L2') {
    legend(
      [
        {
          label: focused ? '选择 ' + opIds(focusOps()) : '全局视图',
          color: focused ? col(cur) : '#087c76',
          width: 175,
        },
        { label: '无独立任务记录', color: '#d5e0ed' },
      ],
      y + 13
    );
  } else {
    textLine(
      margin + pad,
      y + 13,
      phase < 0
        ? '圆角胶囊为张量，带编号的矩形为运算。箭头表示数据流向。'
        : '每行展示一个运算及其输入、输出张量。编号与总体 DAG 一致。',
      14
    );
  }
  textLine(
    width - margin - pad,
    y + 13,
    clip(template + '    ·    ' + revision, 54),
    14,
    '#5b7189',
    500,
    'end'
  );
  const height = y + 37;
  bg.setAttribute('height', height);
  root.setAttribute('viewBox', '0 0 ' + width + ' ' + height);
  root.setAttribute('width', width);
  root.setAttribute('height', height);
  return '<?xml version="1.0" encoding="UTF-8"?>\n' + new XMLSerializer().serializeToString(root);
}
function downloadSvg(which) {
  let url;
  try {
    const xml = exportScene(which);
    const stem = { all: '三图', L1: 'L1-DAG', L2: 'L2-核间调度', L3: 'L3-核内流水' }[which];
    const selection = !focused
      ? []
      : tensor
        ? ['Tensor-' + tensor]
        : focusOps().map((n) => 'Op' + String(n).padStart(2, '0'));
    const name =
      [
        template,
        revision,
        stem,
        ...selection,
        ...(which === 'L1' && phase >= 0 ? ['Stage' + (phase + 1)] : []),
        ...(which === 'L3' || which === 'all' ? [core] : []),
      ]
        .join('-')
        .replace(/[^\p{L}\p{N}_.-]+/gu, '_')
        .slice(0, 140) + '.svg';
    url = URL.createObjectURL(new Blob([xml], { type: 'image/svg+xml;charset=utf-8' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = name;
    a.hidden = true;
    document.body.appendChild(a);
    try {
      a.click();
    } finally {
      a.remove();
    }
    toast('已请求下载 ' + name + ' · 若未保存，可用系统浏览器打开本页');
  } catch (err) {
    console.error(err);
    toast('导出失败，请重新打开页面后再试');
  } finally {
    if (url) setTimeout(() => URL.revokeObjectURL(url), 60000);
  }
}
