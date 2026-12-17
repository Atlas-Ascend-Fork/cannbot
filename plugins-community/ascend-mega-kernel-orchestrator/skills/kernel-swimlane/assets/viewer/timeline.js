/*
This program is free software, you can redistribute it and/or modify it under the terms and conditions of
CANN Open Software License Agreement Version 2.0 (the "License").
Please refer to the License for details. You may not use this file except in compliance with the License.
THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
See LICENSE in the root of the software repository for the full text of the License.
*/
const left = 112,
  right = 24,
  axisTop = 37,
  xy = {};
const area = (k) => (k === 2 ? $('#macro') : $('#micro'));
const rng = (k) => (k === 2 ? range2 : range3);
const line = (x, y, X, Y, c = '#dfe7f1', attrs = '') =>
  '<line x1="' + x + '" y1="' + y + '" x2="' + X + '" y2="' + Y + '" stroke="' + c + '" ' + attrs + '/>';
const rowLabel = (c, n) => (n === 1 ? c : c + '–' + (c + n - 1));
function rangeName(s) {
  if (!physical(s.u)) return s.u + ' · 角色';
  const count = s.hi - s.lo;
  return (
    s.u +
    ' ' +
    rowLabel(s.lo, count) +
    ' · ' +
    count +
    (view.capacity?.[s.u] ? '/' + capacity[s.u] : '') +
    ' 核'
  );
}
function frame(k, h) {
  const [a, b] = rng(k),
    w = Math.max(area(k).clientWidth, innerWidth <= 750 ? 850 : 900),
    ww = w - left - right,
    step = (b - a) / ww;
  const x = (t) => left + (clamp(t, a, b) - a) / step;
  const count = Math.max(4, Math.floor(ww / 133));
  const digits = clamp(2 - Math.floor(Math.log10(Math.abs(scaled((b - a) / count)) || 1)), 2, 12);
  let grid = '',
    axis = txt(5, 21, '时间 / ' + unitText(), 12.5);
  for (let i = 0; i <= count; i++) {
    const t = i === count ? b : a + ((b - a) * i) / count,
      px = x(t);
    axis += txt(
      px,
      21,
      amount(t, digits),
      13,
      '#536e8b',
      'font-family="Consolas,monospace" text-anchor="' +
        (i === 0 ? 'start' : i === count ? 'end' : 'middle') +
        '"'
    );
    grid += line(px, axisTop - 6, px, h - 4, '#bfd1e6', 'stroke-dasharray="4 4" stroke-opacity=".8"');
  }
  xy[k] = { a, b, w, h, step, x };
  const emit = (bg, front) =>
    '<svg viewBox="0 0 ' +
    w +
    ' ' +
    h +
    '" role="group" aria-label="' +
    (k === 2 ? '物理核任务时间轴' : '当前核事件时间轴') +
    '">' +
    axis +
    bg +
    '<g pointer-events="none">' +
    grid +
    '</g>' +
    front +
    '<g pointer-events="none"><rect class="brush" fill="#0e85b9" fill-opacity=".13" stroke="#0e85b9" y="' +
    axisTop +
    '" height="' +
    (h - axisTop - 6) +
    '" visibility="hidden"/><path class="cursor" stroke="#132e49" stroke-dasharray="4 3" stroke-width="1.35" stroke-opacity=".74" d="M0 31V' +
    (h - 5) +
    '" visibility="hidden"/></g></svg>';
  return { a, b, x, w, h, emit };
}
const units = uniq(['AIC', 'AIV', ...S.map((s) => s.u)]).filter(
  (u) => capacity[u] || S.some((s) => s.u === u)
);
function macro() {
  buttons('l2', l2);
  const selectedOps = new Set(focusOps());
  const narrow = new Map();
  const tall = $('#L2').classList.contains('max');
  const bands = new Map();
  let height = axisTop;
  for (const u of units) {
    // Compress undeclared trailing cores without multiplying a representative trace.
    const total = physical(u) ? capacity[u] : 1;
    let count = physical(u) ? 0 : 1;
    for (const name of Object.keys(analysis.cores))
      if (physical(u) && name.startsWith(u)) count = Math.max(count, Number(name.slice(3)) + 1);
    for (const s of S) if (s.u === u) count = Math.max(count, s.hi);
    const padding = total > count ? 42 : 0;
    const pitch = Math.max(
      2,
      Math.min(
        88,
        Math.max(3, Math.floor((tall ? innerHeight * 0.55 : 190) / count), Math.ceil(90 / count))
      )
    );
    const size = count ? Math.min(2100, count * pitch) : 0;
    bands.set(u, { y: height, count, total, row: count ? size / count : 1, size });
    height += size + padding + 18;
  }
  const { a, b, x, w, emit } = frame(2, Math.max(120, height));
  xy[2].bands = bands;
  let bg = '',
    front = '';
  for (const [u, { y, row, size, count, total }] of bands) {
    const titleY = y + (size || 42) / 2;
    if (total > count) {
      const unused = view.unused_units?.includes(u);
      const note = unused
        ? '本方案未使用'
        : count
          ? '其余 ' + (total - count) + ' 核未展开'
          : '未提供核上任务';
      bg +=
        box(
          left,
          y + size + (size ? 4 : 0),
          w - left - right,
          38,
          '#f4f7fb',
          5,
          'stroke="#dbe5f0" stroke-dasharray="5 4"'
        ) +
        txt(
          left - 10,
          y + size + (size ? 27 : 23),
          rowLabel(count, total - count),
          12,
          '#647b94',
          'text-anchor="end"'
        ) +
        txt(left + 16, y + size + (size ? 27 : 23), note, 13, '#506884');
    }
    bg +=
      box(left, y, w - left - right, size, '#edf2f8', 4) +
      txt(3, titleY - 4, clip(u, 9), 15, '#162f4b', bold) +
      txt(3, titleY + 14, physical(u) ? (view.capacity?.[u] ? total + ' 核' : '核号') : '角色', 12);
    if (!physical(u)) continue;
    const group = 2 ** Math.max(0, Math.ceil(Math.log2(18 / row)));
    for (let i = 0; i < count; i += group) {
      const n = Math.min(group, count - i);
      bg += txt(
        left - 10,
        y + (i + n / 2) * row + 4,
        rowLabel(i, n),
        12,
        '#57718b',
        'font-family="Consolas,monospace" text-anchor="end"'
      );
      if (i)
        front += line(
          left,
          y + row * i,
          w - right,
          y + row * i,
          'white',
          'stroke-opacity=".18" pointer-events="none"'
        );
    }
    for (const [key, state] of Object.entries(analysis.cores)) {
      if (!key.startsWith(u)) continue;
      for (const [from, to] of state.known_idle_intervals || [])
        if (to > a && from < b)
          bg += box(x(from), y + Number(key.slice(3)) * row, x(to) - x(from), row, '#d8e2d4', 0);
    }
  }
  for (const s of S) {
    if (!overlap(s, a, b)) continue;
    const band = bands.get(s.u),
      y = band.y + s.lo * band.row,
      h = band.row * (s.hi - s.lo);
    const X = x(s.a),
      dx = x(s.b) - X,
      chosen = s === part && ['task', 'event'].includes(focusKind),
      selected =
        focused &&
        (chosen || (focusKind !== 'task' && focusKind !== 'event' && s.ns.some((n) => selectedOps.has(n)))),
      c = col(selected && s.ns.includes(cur) ? cur : s.n);
    // Keep durations to scale. Small assignments get a separate, accessible target.
    if (!focused && s.ns.length && (dx < 24 || h < 15)) {
      const key = opIds(s.ns);
      if (!narrow.has(key)) narrow.set(key, s);
    }
    const r = Math.min(5, dx / 8, h / 5),
      t = X + dx / 2,
      m = Math.min(0.7, dx * 0.05);
    const desc = segmentLabel(s) + ' · ' + rangeName(s) + ' · ' + interval(s.a, s.b);
    bg +=
      '<g data-s="' +
      s.i +
      '" aria-pressed="' +
      selected +
      '" opacity="' +
      (!focused || selected ? 1 : 0.2) +
      '" role="button" tabindex="0" aria-label="' +
      esc(desc) +
      '">' +
      box(
        Math.min(X, w - right - 1),
        y,
        Math.max(1, dx - 2 * m),
        h,
        c,
        r,
        'opacity="' + (selected ? 1 : 0.9) + '"'
      ) +
      '</g>';
    if (selected && dx <= 3)
      front += line(t, y, t, y + h, '#0b223f', 'stroke-width="2.5" pointer-events="none"');
    if (selected && dx > 3 && h > 2) {
      front += box(
        X + 1,
        y,
        dx - 2,
        h,
        'none',
        r,
        'stroke="' + (chosen ? '#102a48' : c) + '" stroke-width="2.4" pointer-events="none"'
      );
      if (dx > 7 && h > 7)
        front += box(
          X + 2.5,
          y + 1.5,
          dx - 5,
          h - 3,
          'none',
          r,
          'stroke="white" stroke-width="1.4" pointer-events="none"'
        );
    }
    if ((!focused || selected) && dx >= 24 && h >= 15) {
      const full = dx >= 100 && h >= 68;
      front += txt(
        t,
        y + h / 2 + (full ? -14 : 4),
        s.ns.length > 1
          ? dx >= s.ns.length * 45
            ? opIds(s.ns)
            : id(s.n) + '+'
          : dx >= 38
            ? id(s.n)
            : id(s.n).slice(-2),
        dx < 38 ? 11 : 14,
        'white',
        mid + bold
      );
      if (full)
        front +=
          txt(
            t,
            y + h / 2 + 6,
            clip(
              s.ns.length > 1 ? s.ns.map((n) => nameOf(n).split(' ')[0]).join(' · ') : nameOf(s.n),
              Math.floor(dx / 14)
            ),
            13,
            'white',
            mid + bold
          ) + txt(t, y + h / 2 + 26, tm(s.b - s.a), 12, 'white', mid);
    }
  }
  if (!S.length && !physical(units[0]))
    front += txt((left + w - right) / 2, axisTop + 39, '未提供可独立显示的任务区间', 15, '#425b76', mid);
  $('#macro').innerHTML = emit(bg, front);
  $('#macroKey').innerHTML =
    '<span class="square blank"></span> 无独立任务记录　' +
    (focused ? dot(cur) + '选中任务' : '') +
    (bg.includes('#d8e2d4') ? '　<span class="square" style="background:#d8e2d4"></span> 明确空闲' : '');
  const coverage = analysis.view_coverage;
  const count = coverage ? coverage.mapped_operation_count : ops.filter((o) => segs(o.n).length).length;
  const coverageLabel = '<b>核间映射 ' + count + ' / ' + ops.length + ' 个运算</b>';
  const missing = (coverage?.unmapped_operations || []).map((o) => id(number.get(o)));
  const summary =
    coverageLabel +
    '<span class="muted">' +
    (missing.length
      ? '未映射 ' + esc(clip(missing.join('、'), 80)) + ' · 核内记录仍可查看'
      : '选择任务查看对应运算和单核流水') +
    '</span>';
  const parts = segs(cur),
    notes = get(projection, op(cur)?.op)?.coverage_notes || [];
  const shortcuts = [...narrow.entries()]
    .slice(0, 8)
    .map(([ids, s]) =>
      btn('data-part="' + s.i + '" title="' + esc(segmentLabel(s)) + '"', dot(s.n) + ids, 'inline')
    )
    .join('');
  $('#parts').innerHTML = !focused
    ? summary + (shortcuts ? '<span class="muted">窄任务</span>' + shortcuts : '')
    : focusChip() +
      '<span class="muted">' +
      (parts.length ? '相关任务' : '缺少独立时间区间') +
      '</span>' +
      parts
        .map((s) =>
          btn(
            'data-part="' + s.i + '" style="--c:' + col(s.n) + '"',
            esc(rangeName(s)) + '　' + interval(s.a, s.b),
            s === part ? 'activePart' : ''
          )
        )
        .join('') +
      (notes.length ? btn('data-coverage="1"', '覆盖说明 · ' + notes.length) : '');
  moveCursor(cursor);
}
function atTime(t) {
  $('#macroStat').innerHTML =
    '<b class="mono">' +
    tm(t) +
    '</b>' +
    units
      .map((u) => {
        const active = S.filter((s) => s.u === u && s.a <= t && t < s.b);
        const count = active.reduce((q, z) => q + z.hi - z.lo, 0),
          cap = view.capacity?.[u],
          ns = uniq(active.flatMap((z) => (z.ns.length ? z.ns : [0])));
        const unassigned = view.unused_units?.includes(u);
        const sample = plan.schedule_contract?.coverage === 'partial' && !unassigned;
        const countText =
          !count && !unassigned
            ? ''
            : sample
              ? '样本 ' + count + ' 核'
              : cap
                ? count + '/' + cap + ' 核 · ' + amountPercent(count / cap)
                : physical(u)
                  ? count + ' 个已记录核'
                  : '';
        return (
          '<span class="count"><b>' +
          esc(u) +
          '</b> ' +
          (ns.length
            ? ns
                .slice(0, 4)
                .map((n) => dot(n) + id(n))
                .join(' ') + (ns.length > 4 ? ' …' : '')
            : unassigned
              ? '未使用'
              : '无独立记录') +
          '　' +
          countText +
          '</span>'
        );
      })
      .join('') +
    '<span class="push"></span><span class="muted cap">按任务分配统计，不代表实际利用率</span>';
}
function amountPercent(x) {
  return Number((100 * x).toFixed(1)) + '%';
}
function moveCursor(t) {
  for (const k of [2, 3]) {
    const el = area(k).querySelector('.cursor'),
      p = xy[k];
    if (!el || !p) continue;
    el.setAttribute('visibility', t >= p.a && t < p.b ? 'visible' : 'hidden');
    el.setAttribute('transform', 'translate(' + p.x(t) + ' 0)');
  }
  atTime(t);
}
function micro() {
  const highlights = new Set(focusOps());
  const rows = coreRows(),
    order = ['MTE2', 'MTE1', 'MAD', 'FIXP', 'VF', 'MTE3', 'SCALAR'];
  const rank = (key) => order.indexOf(key.split(' · ')[0]);
  const lanes = uniq(rows.map((e) => e.lane)).sort(
    (a, b) => (rank(a) < 0 ? 99 : rank(a)) - (rank(b) < 0 ? 99 : rank(b))
  );
  const tall = $('#L3').classList.contains('max'),
    row = tall ? clamp(Math.floor((innerHeight - 405) / (lanes.length || 1)), 55, 128) : 54;
  const { a, b, x, w, emit } = frame(3, axisTop + Math.max(1, lanes.length) * row + 1);
  let bg = '',
    front = '';
  for (const [i, lane] of lanes.entries()) {
    const y = axisTop + i * row,
      cy = y + row / 2 - 2;
    bg +=
      box(left, y, w - left - right, row - 4, i % 2 ? '#f2f6fb' : '#ecf2f8', 4) +
      txt(5, cy + 5, clip(lane, 12), 14, '#354e6a', bold + ' font-family="Consolas,monospace"');
    if (l3 !== 'part' && part && overlap(part, a, b))
      bg += box(x(part.a), y, x(part.b) - x(part.a), row - 4, col(cur), 0, 'opacity=".08"');
    const es = rows.filter(
      (e) => e.lane === lane && (overlap(e, a, b) || (e.d === 0 && e.a === b && part && hasEvent(part, e)))
    );
    for (const e of es) {
      const sel = event === e,
        focus =
          !focused ||
          sel ||
          (focusKind === 'task'
            ? hasEvent(part, e)
            : focusKind !== 'event' && e.ns.some((n) => highlights.has(n))),
        related = event && (event.before.has(e) || event.after.has(e)),
        dx = x(e.b) - x(e.a),
        X = x(e.a),
        color =
          e.kind === 'service' && e.n
            ? col(focus && e.ns.includes(cur) ? cur : e.n)
            : e.kind === 'service'
              ? '#526579'
              : col(0);
      front +=
        '<g data-e="' +
        e.i +
        '" aria-pressed="' +
        (focused && focus) +
        '" opacity="' +
        (focus ? 1 : related ? 0.65 : 0.22) +
        '" role="button" tabindex="0" aria-label="' +
        esc(e.id) +
        '">';
      if (!e.d) {
        const xx = clamp(X, left + 6, w - right - 6);
        front +=
          '<path d="M' +
          xx +
          ' ' +
          (cy - 9) +
          ' l8 9 -8 9 -8 -9Z" fill="' +
          color +
          '" stroke="' +
          (sel ? '#132d48' : 'white') +
          '" stroke-width="' +
          (sel ? 2.5 : 1.25) +
          '"/>';
      } else {
        const cut = Math.min(dx / 10, 0.85),
          sizeX = Math.max(0.9, dx - 2 * cut),
          r = Math.min(dx * 0.08, 5);
        front += box(
          X + cut,
          y + 6,
          sizeX,
          row - 16,
          color,
          r,
          'opacity="' +
            (focused && !focus ? 0.85 : 1) +
            '"' +
            (sel
              ? ' stroke="#112947" stroke-width="2.6"'
              : focused && focus
                ? ' stroke="#183654" stroke-width="1.4"'
                : '')
        );
        if (sel && sizeX > 8)
          front += box(
            X + cut + 2,
            y + 8,
            sizeX - 4,
            row - 20,
            'none',
            r,
            'stroke="#fff" stroke-width="1.4"'
          );
        const msg = (e.n && (e.n !== cur || e.ns.length > 1) ? opIds(e.ns) + ' ' : '') + e.name;
        if (dx > msg.length * 12 + 10)
          front += txt(
            X + dx / 2,
            cy + 5,
            msg,
            13,
            focus || e.kind !== 'service' ? 'white' : '#18324e',
            mid + bold
          );
        else if (dx > 42 && e.n)
          front += txt(
            X + dx / 2,
            cy + 5,
            e.ns.length > 1 ? (dx > 92 ? opIds(e.ns) : id(e.n) + '+') : id(e.n),
            13,
            focus ? 'white' : '#18324e',
            mid + bold
          );
      }
      front += '</g>';
    }
  }
  if (!rows.length)
    front += txt((left + w - right) / 2, axisTop + 29, '未展开该核的流水事件', 15, '#526579', mid);
  if (l3 !== 'part' && part)
    for (const t of [part.a, part.b])
      if (t >= a && t <= b)
        front += line(
          x(t),
          axisTop,
          x(t),
          axisTop + lanes.length * row,
          col(cur),
          'stroke-width="1.5" stroke-dasharray="4 3" pointer-events="none"'
        );
  $('#micro').innerHTML = emit(bg, front);
  buttons('l3', l3);
  const choices = uniq([...coreChoices(), ...allCores]);
  $('#core').innerHTML =
    (core ? '' : '<option value="">未指定核</option>') +
    choices
      .map(
        (c) =>
          '<option ' +
          (c === core ? 'selected' : '') +
          ' value="' +
          esc(c) +
          '">' +
          esc(c) +
          (part && !part.rows.has(c) ? ' · 其他任务' : '') +
          '</option>'
      )
      .join('');
  $('#coretitle').innerHTML = focused ? focusChip() : '<span class="muted">全核时序</span>';
  $('#coreSummary').innerHTML =
    '<b>' +
    esc(core || '无物理核') +
    '</b><span>' +
    esc(clip(sourceIds().join(' / '), 42)) +
    '</span><span>' +
    (focusKind === 'op' || tensor ? linked() : selectedEvents()).length +
    ' 个关联事件</span><span>' +
    (part
      ? (part.ns.length > 1 ? '融合任务时长 ' : '任务时长 ') + '<b>' + tm(part.b - part.a) + '</b>'
      : focused
        ? '无独立边界'
        : '') +
    '</span><span class="push"></span><span class="muted">视窗 ' +
    tm(b - a) +
    '</span>';
  $('#microDesc').innerHTML =
    (focused
      ? dot(cur) + '当前选择　<span class="square" style="background:#c3d0df"></span> 其他事件　'
      : '') + '<span style="color:#997533">◆</span> 同步　·　拖选放大，双击复位';
  $('#track').hidden = !handoffs.length;
  moveCursor(cursor);
}
function setWindow(k, a, b) {
  if (k === 2) {
    range2 = windowOf(a, b);
    l2 = 'custom';
    macro();
  } else {
    range3 = windowOf(a, b);
    l3 = 'custom';
    micro();
    evInfo();
  }
  hideTip();
}
function zoom(k, dir) {
  const [a, b] = rng(k),
    m = (a + b) / 2,
    d = (b - a) * (dir === '+' ? 0.25 : 1);
  setWindow(k, m - d, m + d);
}
