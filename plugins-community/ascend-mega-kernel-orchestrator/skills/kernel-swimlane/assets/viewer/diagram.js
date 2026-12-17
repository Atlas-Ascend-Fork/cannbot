// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

// Layout is derived only from the visible tensor graph. Folding a row is a visual
// choice; it adds neither computation dependencies nor scheduling constraints.
function dag() {
  const nodes = ops.filter((o) => phase < 0 || o.s === phase);
  const visible = new Set(nodes.map((o) => o.n));
  const incoming = new Map(nodes.map((o) => [o.n, []]));
  const outgoing = new Map(nodes.map((o) => [o.n, []]));
  const edges = deps.filter((d) => visible.has(d.a) && visible.has(d.b));
  for (const d of edges) {
    incoming.get(d.b).push(d.a);
    outgoing.get(d.a).push(d.b);
  }
  const producer = (key) => (Object.prototype.hasOwnProperty.call(sources, key) ? sources[key] : null);
  const consumers = (key) => (Array.isArray(sinks[key]) ? sinks[key] : []);
  // A fused task can select several DAG nodes. Limit emphasis to this stage.
  const selected = new Set(focusOps().filter((n) => visible.has(n)));
  const activeOps = [...selected].map(op);
  const io = (side) => uniq(activeOps.flatMap((o) => o[side]));
  const related = new Set(activeOps.flatMap((o) => [...incoming.get(o.n), ...outgoing.get(o.n)]));
  const highlighted = new Set(tensor ? [tensor] : [...io('inputs'), ...io('outputs')]);
  const dim = selected.size > 0 || !!tensor;
  const shape = (t) => (Array.isArray(t.shape) ? t.shape.join(' × ') : String(t.shape ?? ''));
  const token = (k) => btn('data-ten="' + esc(k) + '"', esc(k));
  const ref = (n) => btn('data-n="' + n + '"', dot(n) + id(n));
  const note = '<div class="push"></div><span class="muted">点选张量查看来源与去向</span>';
  const t = tensors[tensor];
  $('#ioStrip').innerHTML =
    tensor && t
      ? '<b>' +
        esc(tensor) +
        '</b><span>' +
        esc([t.label || t.name, t.dtype, shape(t)].filter(Boolean).join(' · ')) +
        '</span><span>来源</span>' +
        (producer(tensor) ? ref(producer(tensor)) : '外部输入') +
        '<span>去向</span>' +
        (consumers(tensor).map(ref).join('') || '外部输出') +
        '<div class="push"></div>' +
        btn('data-ten="' + esc(tensor) + '"', '取消高亮 ×')
      : selected.size
        ? [...selected].map(badge).join('') +
          '<span>输入</span>' +
          io('inputs').map(token).join('') +
          '<span>输出</span>' +
          io('outputs').map(token).join('') +
          note
        : '<span>点击空白处取消选择 · Esc 恢复全局</span>';
  $('#legend').innerHTML =
    btn('data-phase="-1"', '全部阶段') +
    stages
      .map((s, i) =>
        btn('data-phase="' + i + '" style="--c:' + esc(s.color) + '"', '<i class="dot"></i>' + esc(s.label))
      )
      .join('') +
    '<div class="push"></div><span class="muted">点击运算联动三图 · 双击定位核间任务</span>';
  buttons('phase', phase);

  // Longest-path layers, independent of the order of nodes in the source file.
  const waiting = new Map(nodes.map((o) => [o.n, incoming.get(o.n).length]));
  const queue = nodes.filter((o) => !waiting.get(o.n)).map((o) => o.n);
  const rank = new Map(),
    layers = [];
  for (const n of queue) {
    const level = incoming.get(n).reduce((r, p) => Math.max(r, rank.get(p) + 1), 0);
    rank.set(n, level);
    (layers[level] ??= []).push(n);
    for (const next of outgoing.get(n)) {
      waiting.set(next, waiting.get(next) - 1);
      if (!waiting.get(next)) queue.push(next);
    }
  }
  const host = $('#dag');
  if (!layers.length || rank.size !== nodes.length) {
    host.innerHTML =
      '<svg viewBox="0 0 900 100">' +
      txt(450, 53, nodes.length ? '运算依赖存在环，请检查计划' : '当前阶段没有运算', 16, '#58708b', mid) +
      '</svg>';
    return;
  }
  const pitch = 192,
    card = 148,
    row = 86,
    first = 178,
    radius = 24;
  const pos = new Map(),
    bands = [];
  let begin = 0,
    y0 = 54,
    widest = 1;
  while (begin < layers.length) {
    let end = Math.min(begin + 7, layers.length);
    if (end < layers.length) {
      // Prefer a narrow frontier so as few paths as possible cross the fold.
      let best = Infinity;
      for (let split = begin + 5; split <= Math.min(begin + 7, layers.length - 2); split++) {
        const cost = layers[split - 1].length + Math.abs(layers.length - split - (split - begin)) / 8;
        if (cost < best) {
          end = split;
          best = cost;
        }
      }
    }
    const band = { index: bands.length, top: y0, rows: 1 };
    for (let i = begin; i < end; i++) {
      const taken = new Set();
      for (const n of layers[i].sort((a, b) => a - b)) {
        const parents = incoming.get(n).filter((p) => rank.get(p) >= begin);
        parents.sort(
          (a, b) => rank.get(b) - rank.get(a) || outgoing.get(a).length - outgoing.get(b).length || a - b
        );
        let lane = 0;
        for (const p of parents) {
          if (!taken.has(pos.get(p).lane)) {
            lane = pos.get(p).lane;
            break;
          }
        }
        while (taken.has(lane)) lane++;
        taken.add(lane);
        pos.set(n, { x: first + pitch * (i - begin), y: y0 + lane * row, lane, band });
        band.rows = Math.max(band.rows, lane + 1);
      }
    }
    widest = Math.max(widest, end - begin);
    y0 += band.rows * row + 26;
    bands.push(band);
    begin = end;
  }
  // Recompute the boundary at each filter, exposing intermediate tensors
  // crossing a stage boundary without adding any fake producer/consumer.
  const inputs = new Map(),
    outputs = new Map();
  for (const o of nodes) {
    for (const k of o.inputs)
      if (!visible.has(producer(k))) {
        if (!inputs.has(k)) inputs.set(k, []);
        inputs.get(k).push(o.n);
      }
    for (const k of o.outputs) {
      if (tensors[k]?.kind === 'output' || consumers(k).some((n) => !visible.has(n))) outputs.set(k, [o.n]);
    }
  }
  const width = first * 2 + pitch * (widest - 1) + card;
  const height = Math.max(y0 - 16, 42 + 65 * Math.max(inputs.size, outputs.size), 166);
  const ink = '#007d71',
    line = '#849fba',
    muted = '#49637d';
  const pathColors = [line, ink, selected.size === 1 ? col(activeOps[0].n) : ink];
  const defs =
    '<defs>' +
    pathColors
      .map(
        (c, i) =>
          '<marker id="dag-arrow-' +
          i +
          '" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto" markerUnits="userSpaceOnUse">' +
          '<path d="M0 0L7 3.5L0 7Z" fill="' +
          esc(c) +
          '"/></marker>'
      )
      .join('') +
    '</defs>';
  const wires = [[], []],
    cards = [],
    frames = [];
  function connect(path, focus, attrs, description, external = false) {
    const i = focus ? (tensor || external ? 1 : 2) : 0;
    const opacity = focus ? 1 : dim ? 0.16 : external ? 0.53 : 0.86;
    wires[focus ? 1 : 0].push(
      '<path d="' +
        path +
        '" fill="none" stroke="' +
        esc(pathColors[i]) +
        '" stroke-width="' +
        (focus ? 2.2 : 1.4) +
        '" opacity="' +
        opacity +
        '" stroke-linejoin="round" marker-end="url(#dag-arrow-' +
        i +
        ')" ' +
        attrs +
        '><title>' +
        esc(description) +
        '</title></path>'
    );
  }
  function port(all, value, span = 14) {
    return all.length < 2 ? 0 : ((2 * all.indexOf(value)) / (all.length - 1) - 1) * span;
  }
  for (const d of edges) {
    const a = pos.get(d.a),
      b = pos.get(d.b);
    const x = a.x + card,
      y = a.y + port(outgoing.get(d.a), d.b);
    const u = b.x - 3,
      v = b.y + port(incoming.get(d.b), d.a);
    const focus = tensor ? d.keys.includes(tensor) : selected.has(d.a) || selected.has(d.b);
    let path = 'M' + x + ' ' + y;
    if (a.band === b.band && u - x < pitch) {
      path += ' C' + (x + 22) + ' ' + y + ' ' + (u - 22) + ' ' + v + ' ' + u + ' ' + v;
    } else {
      const track = a.band !== b.band ? b.band.top - row / 2 - 8 : b.y - row / 2;
      const offset = (d.a % 4) * 3;
      path +=
        ' H' + (x + 14 + offset) + ' V' + (track + offset) + ' H' + (u - 14 - offset) + ' V' + v + ' H' + u;
    }
    connect(path, focus, 'data-src="' + d.a + '" data-dst="' + d.b + '"', d.keys.join(' · '));
  }
  function fit(value, budget) {
    const s = String(value),
      chars = Array.from(s);
    let length = 0,
      out = '';
    for (const c of chars) {
      length += /[^\x00-\xff]/.test(c) ? 1 : 0.61;
      if (length > budget) return out + '…';
      out += c;
    }
    return out;
  }
  function boundary(map, output) {
    if (!map.size) return;
    const w = 120,
      x = output ? width - w - 12 : 12;
    const sorted = [...map].sort((a, b) => pos.get(a[1][0]).y - pos.get(b[1][0]).y);
    cards.push(txt(x + w / 2, 21, output ? '输出张量' : '输入张量', 14, muted, mid + bold));
    for (const [index, [k, targets]] of sorted.entries()) {
      const t = tensors[k] || {},
        active = highlighted.has(k),
        color = active ? ink : line;
      const y = 34 + ((height - 42) * (index + 0.5)) / sorted.length;
      const meta =
        [t.dtype, shape(t).replace(/ × /g, '×')].filter(Boolean).join(' ') || t.label || t.name || '';
      const desc = [k, t.label || t.name, t.dtype, shape(t)].filter(Boolean).join(' · ');
      for (const n of targets) {
        const p = pos.get(n),
          offset = (index % 5) * 3;
        const focus = tensor ? tensor === k : selected.has(n);
        const rail = p.y - row / 2 + offset;
        let path;
        if (output) {
          path = 'M' + (p.x + card) + ' ' + p.y + ' H' + (p.x + card + 15);
          if (p.x + card < x - 60) path += ' V' + rail + ' H' + (x - 22 - offset);
          path += ' V' + y + ' H' + (x - 3);
        } else {
          path = 'M' + (x + w) + ' ' + y + ' H' + (x + w + 12 + offset);
          if (p.x > first) path += ' V' + rail + ' H' + (p.x - 18 - offset);
          const targetY = p.y + port(op(n).inputs, k, 16);
          path += ' V' + targetY + ' H' + (p.x - 3);
        }
        connect(path, focus, 'data-wire="' + esc(k) + '" data-op="' + n + '"', desc, true);
      }
      cards.push(
        '<g class="ten" data-ten="' +
          esc(k) +
          '" role="button" tabindex="0" aria-label="' +
          esc(desc) +
          '" aria-pressed="' +
          (tensor === k) +
          '" opacity="' +
          (dim && !active ? 0.24 : 1) +
          '"><title>' +
          esc(desc) +
          '</title>' +
          box(
            x,
            y - radius,
            w,
            radius * 2,
            active ? '#dff5ef' : '#fff',
            radius,
            'class="tensor-bg" stroke="' + color + '" stroke-width="' + (active ? 2 : 1.3) + '"'
          ) +
          txt(x + w / 2, y + (meta ? -3 : 5), fit(k, 6.6), 14, active ? ink : '#213f59', mid + bold) +
          (meta ? txt(x + w / 2, y + 14, fit(meta, 10.7), 10.8, muted, mid) : '') +
          '</g>'
      );
    }
  }
  boundary(inputs, false);
  boundary(outputs, true);
  const byRow = new Map();
  for (const o of nodes) {
    const n = o.n,
      p = pos.get(n),
      color = esc(col(n));
    const lit = selected.has(n);
    const x = p.x,
      y = p.y - radius;
    if (!byRow.has(y)) byRow.set(y, []);
    byRow.get(y).push(o);
    const current = label(n);
    cards.push(
      '<g class="node" data-n="' +
        n +
        '" tabindex="0" role="button" aria-label="' +
        esc(current) +
        '" aria-pressed="' +
        lit +
        '" opacity="' +
        (!dim || lit ? 1 : related.has(n) ? 0.54 : 0.22) +
        '">' +
        '<title>' +
        esc(current + ' · ' + o.op) +
        '</title>' +
        (lit
          ? box(
              x - 4,
              y - 4,
              card + 8,
              56,
              'none',
              12,
              'stroke="' + color + '" stroke-opacity=".27" stroke-width="3.5"'
            )
          : '') +
        box(x, y, card, 48, '#fff') +
        box(
          x,
          y,
          card,
          48,
          color,
          9,
          'class="body" stroke="' +
            color +
            '" stroke-width="' +
            (lit ? 2.6 : 1.2) +
            '" fill-opacity="' +
            (lit ? 0.14 : 0.065) +
            '" stroke-opacity="' +
            (lit ? 1 : 0.65) +
            '"'
        ) +
        box(x + 8, y + 12, 36, 24, color, 5) +
        txt(
          x + 26,
          y + 29,
          id(n),
          n > 99 ? 11 : 13,
          '#fff',
          mid + bold + ' font-family="Consolas,monospace"'
        ) +
        txt(x + 96, y + 29, fit(nameOf(n), 5.6), 14, '#17314d', mid + bold) +
        '</g>'
    );
  }
  for (const [y, group] of byRow) {
    group.sort((a, b) => pos.get(a.n).x - pos.get(b.n).x);
    for (let i = 0; i < group.length; i++) {
      const start = group[i],
        x = pos.get(start.n).x;
      while (
        group[i + 1] &&
        group[i + 1].s === start.s &&
        pos.get(group[i + 1].n).x === pos.get(group[i].n).x + pitch
      )
        i++;
      if (stages[start.s]) {
        frames.push(
          box(
            x - 8,
            y - 8,
            pos.get(group[i].n).x - x + card + 16,
            64,
            esc(col(start.n)),
            12,
            'fill-opacity=".024" stroke="' +
              esc(col(start.n)) +
              '" stroke-opacity=".35" stroke-dasharray="5 4"'
          )
        );
      }
    }
  }
  host.style.width =
    scale === 0 ? '100%' : 'max(' + 100 * scale + '%, ' + Math.round(width * scale * 0.8) + 'px)';
  const canvasWidth = Math.max(width, 1020);
  host.innerHTML =
    '<svg viewBox="0 0 ' +
    canvasWidth +
    ' ' +
    height +
    '" role="group" aria-label="计算 DAG">' +
    defs +
    '<g transform="translate(' +
    (canvasWidth - width) / 2 +
    ' 0)">' +
    '<g opacity="' +
    (dim ? 0.45 : 1) +
    '">' +
    frames.join('') +
    '</g>' +
    wires[0].join('') +
    wires[1].join('') +
    cards.join('') +
    '</g></svg>';
}
