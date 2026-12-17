/*
This program is free software, you can redistribute it and/or modify it under the terms and conditions of
CANN Open Software License Agreement Version 2.0 (the "License").
Please refer to the License for details. You may not use this file except in compliance with the License.
THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
See LICENSE in the root of the software repository for the full text of the License.
*/
function table(head, rows) {
  return (
    '<div class="scroll"><table><thead><tr>' +
    head.map((h) => '<th>' + esc(h) + '</th>').join('') +
    '</tr></thead><tbody>' +
    rows
      .map(
        (row) =>
          '<tr>' +
          row
            .map(
              (value) =>
                '<td' +
                (String(value).length > 28 ? ' class="wraptext"' : '') +
                '>' +
                esc(value ?? '—') +
                '</td>'
            )
            .join('') +
          '</tr>'
      )
      .join('') +
    '</tbody></table></div>'
  );
}
function evBtn(e) {
  return btn(
    'data-ev="' + e.i + '" title="' + esc(e.id) + '"',
    dot(e.n) + esc((e.core === core ? '' : e.core + ' · ') + clip(e.name, 32)),
    event === e ? 'activePart' : ''
  );
}
function eventList(rows) {
  return rows.length
    ? '<div class="row evList">' + rows.map(evBtn).join('') + '</div>'
    : '<p class="note">未记录关联事件</p>';
}
function evInfo() {
  const e = event;
  const rows =
    l3 === 'part'
      ? selectedEvents()
      : l3 === 'op'
        ? linked()
        : coreRows().filter((x) => overlap(x, ...range3));
  let html = '';
  if (!e) {
    html =
      '<div class="row"><b>' +
      esc(focusLabel()) +
      '</b><code>' +
      esc(op(cur)?.op || '') +
      '</code><span class="muted">' +
      (part ? '任务区间 ' + interval(part.a, part.b) : focused ? '无独立时间区间' : '') +
      '</span><span class="push"></span><span class="muted">点击事件查看依赖与时间依据</span></div>';
  } else {
    const d = e.item,
      signals = list(e.wait_for)
        .map((k) => byId.get(k))
        .filter(Boolean);
    html =
      '<div class="row"><b class="mono">' +
      esc(e.id) +
      '</b>' +
      e.ns.map(nodeBtn).join('') +
      '<span class="push"></span>' +
      btn('data-evclear="1"', '关闭详情 ×') +
      '</div>';
    html +=
      '<div class="row">' +
      esc(
        [
          e.name,
          e.task,
          e.engine,
          e.kind,
          list(d.route).join(' → '),
          d.bytes != null ? d.bytes + ' B' : '',
          d.tile != null ? 'Tile ' + repr(d.tile) : '',
        ]
          .filter(Boolean)
          .join(' · ')
      ) +
      '<b>' +
      interval(e.a, e.b) +
      '　跨度 ' +
      tm(e.d) +
      '</b></div>';
    html +=
      '<p class="note">' +
      esc(
        [
          d.cost?.source,
          d.cost?.evidence,
          d.buffer,
          d.version,
          d.reads && '读 ' + repr(d.reads),
          d.writes && '写 ' + repr(d.writes),
        ]
          .filter(Boolean)
          .join(' · ')
      ) +
      '</p>';
    for (const note of plan.annotations || [])
      if (note.anchor.event === e.id)
        html += '<p class="note"><b>' + esc(note.title) + '</b> ' + esc(note.description) + '</p>';
    for (const [caption, items] of [
      ['等待的信号', signals],
      ['前置事件', [...e.before].filter((x) => !signals.includes(x))],
      ['后续事件', [...e.after]],
    ]) {
      if (items.length)
        html +=
          '<div class="row evList"><span class="muted">' +
          caption +
          '</span>' +
          items.map(evBtn).join('') +
          '</div>';
    }
  }
  if (rows.length)
    html +=
      '<div class="row"><span class="muted">当前范围</span>' +
      rows.slice(0, 7).map(evBtn).join('') +
      (rows.length > 7 ? btn('data-list="1"', '全部 ' + rows.length + ' 个 →') : '') +
      '</div>';
  const other = linked().filter((e) => !hasEvent(part, e));
  if (part && other.length)
    html +=
      '<div class="row">' +
      btn('data-l3="op"', '查看本核全部关联 · 另有 ' + other.length + ' 个事件') +
      '</div>';
  $('#evInfo').innerHTML = html;
}
function bindings() {
  const ids = new Set(sourceIds()),
    rows = selectedEvents();
  const eventIds = new Set(rows.map((e) => e.id));
  return (tiling.bindings || []).filter(
    (b) =>
      b.op === op(cur)?.op &&
      ids.has(b.task) &&
      (!b.cores || b.cores.includes(core)) &&
      (!b.events || b.events.some((k) => eventIds.has(k)))
  );
}
const size = (x) =>
  x == null
    ? '—'
    : x >= 1048576 && x % 1048576 === 0
      ? x / 1048576 + ' MiB'
      : x >= 1024 && x % 1024 === 0
        ? x / 1024 + ' KiB'
        : fmt(x) + ' B';
const dims = (t) =>
  Object.entries(t || {})
    .map(([k, v]) => k + '=' + repr(v))
    .join(' × ');
const tensorRows = (o) =>
  [...o.inputs, ...o.outputs].map((k, i) => {
    const t = tensors[k];
    return [
      i < o.inputs.length ? '输入' : '输出',
      k,
      t.name || t.label,
      t.dtype,
      Array.isArray(t.shape) ? t.shape.join(' × ') || '标量' : t.shape,
      t.storage,
    ];
  });
function inspect() {
  const o = op(cur);
  if (!o) {
    $('#inspector').innerHTML =
      '<div class="row"><b>选择运算查看张量和分块配置</b>' +
      ops.map((o) => nodeBtn(o.n)).join('') +
      '</div>';
    return;
  }
  const bs = bindings(),
    ids = uniq(bs.map((b) => b.profile)),
    ps = ids.map((k) => tiling.profiles[k]);
  const alloc = uniq(ps.flatMap((p) => p.allocations || []));
  const levels = ps.flatMap((p) =>
    p.levels.map((l) => [
      l.level,
      dims(l.tile),
      list(l.loop_order || p.loop_order).join(' → ') || '—',
      l.layout,
      repr(l.tail) || '—',
    ])
  );
  const owners = focusOps();
  let html =
    (owners.length > 1
      ? '<div class="row"><b>关联运算 · 选择一个查看 Tiling</b>' + owners.map(nodeBtn).join('') + '</div>'
      : '') +
    '<div class="insTop">' +
    chip(cur) +
    '<code>' +
    esc(o.op) +
    '</code><span>' +
    esc(o.op_type) +
    '</span><span class="formula">' +
    esc(o.formula || o.detail || o.label) +
    '</span><span class="push"></span><b>' +
    esc(core) +
    '</b></div>';
  const neighbors = (k) =>
    deps
      .filter((d) => d[k] === cur)
      .map((d) => nodeBtn(k === 'a' ? d.b : d.a))
      .join('') || '<span class="muted">外部张量</span>';
  html +=
    '<div class="row note">上游 ' +
    neighbors('b') +
    '<span class="hr"></span>下游 ' +
    neighbors('a') +
    '</div>';
  html +=
    '<div class="cols"><div><h3>输入与输出张量</h3>' +
    table(['方向', 'ID', '张量', 'Dtype', 'Shape', '存储'], tensorRows(o)) +
    '</div><div><h3>轴切分与布局</h3>';
  html += levels.length
    ? table(['层级', 'Tile', '循环顺序', '布局', '尾块'], levels)
    : '<p class="note">当前选择未记录 Tiling。</p>';
  if ((selectedRow()?.tiling_by_op?.[o.op] || selectedRow()?.tiling)?.status === 'partial')
    html += '<p class="note">只有部分事件记录了 Tiling。</p>';
  for (const b of bs) {
    const p = tiling.profiles[b.profile];
    html +=
      '<p class="note"><code>' +
      esc(b.profile) +
      '</code>　' +
      esc(
        [p.role, b.task, repr(p.axis_ranges), b.valid_shape && '有效范围 ' + repr(b.valid_shape)]
          .filter(Boolean)
          .join(' · ')
      ) +
      '</p>';
  }
  html += '</div></div>';
  if (alloc.length) {
    const rows = alloc.map((k) => {
      const z = tiling.allocations[k],
        p = tiling.pools[z.pool];
      return [
        k,
        p.level + ' · ' + p.scope,
        z.label,
        z.copies,
        size(z.bytes_per_copy),
        size(z.bytes_per_copy * z.copies),
        size(z.alignment),
        z.rotation,
        z.release,
      ];
    });
    html +=
      '<h3>缓冲区配置　<span class="muted">' +
      alloc.length +
      ' 项 · ' +
      esc(core) +
      '</span></h3>' +
      table(
        ['Buffer', '范围', '用途', '份数', '每份大小', '配置大小', '对齐', '轮转方式', '释放条件'],
        rows
      );
    html += '<p class="note">按配置 ID 去重。配置可能由多个运算共用，表内大小不能相加作为峰值占用。</p>';
    html +=
      '<details><summary>容量、布局与地址</summary>' +
      table(
        ['Buffer', '池容量', '布局', 'Bank', 'Offset', 'Slots'],
        alloc.map((k) => {
          const z = tiling.allocations[k];
          return [k, size(tiling.pools[z.pool].capacity_bytes), z.layout, z.bank, z.offset, repr(z.slots)];
        })
      ) +
      '</details>';
  }
  if (tensor) {
    const routes = (plan.transfer_coverage || []).filter((t) => t.tensor_id === tensor);
    if (routes.length)
      html +=
        '<h3>' +
        esc(tensor) +
        ' · 搬运路径</h3>' +
        table(
          ['运算', '路径', '状态', '说明'],
          routes.map((t) => [t.op_id, list(t.route).join(' → '), t.status, t.reason])
        );
    for (const [title, kind] of [
      ['发布', 'publications'],
      ['消费', 'consumptions'],
    ]) {
      const entries = (plan.schedule_contract?.[kind] || []).filter(
        (x) => x.tensor === tensor && byId.get(x.event)?.core === core
      );
      if (entries.length)
        html +=
          '<details><summary>' +
          esc(tensor + ' · ' + core + ' · ' + title) +
          ' ' +
          entries.length +
          '</summary>' +
          eventList(uniq(entries.map((x) => byId.get(x.event)))) +
          table(
            ['事件', '版本', '分片'],
            entries.map((x) => [x.event, x.version, repr(x.parts || x.part)])
          ) +
          '</details>';
    }
  }
  $('#inspector').innerHTML = html;
}
function about() {
  const notes = uniq([...(analysis.limits || []), ...(plan.unknowns || [])]);
  popup(
    '执行计划说明',
    '<p><b>' +
      esc(template + ' · ' + revision) +
      '</b>　' +
      esc(plan.when) +
      '</p><p>' +
      esc(view.summary) +
      '</p>' +
      '<p>' +
      esc(clockLabel) +
      ' · ' +
      tm(maxTime - minTime) +
      '。编号按当前模板 DAG 顺序生成，跨修订请使用原始 ID。色块显示同一运算的完整任务区间。空白只表示没有独立任务记录。占比按当前时刻分配的物理核计算。</p>' +
      '<p>选择任务可查看单核流水、同步依赖与 Tiling。共享事件和缺少独立区间的记录仍可通过事件搜索定位。导出保留当前筛选和时间范围，SVG 是静态图。</p>' +
      '<p>任务投影状态　' +
      esc(analysis.operation_projection?.status || '未提供') +
      '</p><ul>' +
      notes.map((x) => '<li>' + esc(repr(x)) + '</li>').join('') +
      '</ul>' +
      (plan.annotations || [])
        .map(
          (x) =>
            '<p><b>' +
            esc(x.title) +
            '</b>　' +
            esc(x.description) +
            ' ' +
            evBtn(byId.get(x.anchor.event)) +
            '</p>'
        )
        .join('')
  );
}
async function copyRef(mode) {
  const o = op(cur),
    target = event?.id || tensor || (focusKind === 'task' && selectedRow()?.segment_id) || o?.op || core;
  const ref = [template, revision, target].join('/');
  const context = [
    ref,
    focusLabel(),
    core,
    selectedRow()?.segment_id,
    part && interval(part.a, part.b),
    event?.id,
  ]
    .filter(Boolean)
    .join(' · ');
  const text =
    mode === 'detail' && o
      ? [
          context,
          o.formula || o.label,
          ...tensorRows(o).map((row) => row.join(' | ')),
          ...bindings().map(
            (b) =>
              b.profile +
              ' ' +
              tiling.profiles[b.profile].levels.map((l) => l.level + ' ' + dims(l.tile)).join(', ')
          ),
        ].join('\n')
      : context;
  try {
    await navigator.clipboard.writeText(text);
    toast('已复制评审信息');
  } catch {
    popup('复制评审信息', '<code>' + esc(text) + '</code>');
  }
}
