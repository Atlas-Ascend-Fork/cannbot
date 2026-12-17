/*
This program is free software, you can redistribute it and/or modify it under the terms and conditions of
CANN Open Software License Agreement Version 2.0 (the "License").
Please refer to the License for details. You may not use this file except in compliance with the License.
THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
See LICENSE in the root of the software repository for the full text of the License.
*/
/* One scope per mounted template. No host or network dependencies. */
const { plan, analysis, event_ops = {}, op_names = {} } = data;
const $ = (q) => root.querySelector(q),
  $$ = (q) => Array.from(root.querySelectorAll(q));
const abort = new AbortController();
function listen(node, type, fn, options = {}) {
  node.addEventListener(type, fn, { ...options, signal: abort.signal });
}
const esc = (s) =>
  String(s ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]
  );
const list = (x) => (x == null ? [] : Array.isArray(x) ? x : [x]);
const repr = (x) => (typeof x === 'object' && x !== null ? JSON.stringify(x) : String(x ?? ''));
const uniq = (xs) => [...new Set(xs)],
  clamp = (x, a, b) => Math.max(a, Math.min(x, b));
const clip = (s, len = 22) => (s.length > len ? s.slice(0, len - 1) + '…' : s);
const get = (obj, k) => (obj && Object.hasOwn(obj, k) ? obj[k] : undefined);
const record = () => Object.create(null);
const { tensors, revision, id: template } = plan;
const view = plan.presentation || {},
  tiling = plan.tiling_plan || {};
const stages = [...(view.stages || [])],
  defaultStage = stages.length;
const number = new Map(plan.dag.map(({ op }, i) => [op, i + 1]));
const ops = plan.dag.map((row, i) => {
  const spec = plan.ops[row.op];
  const s = stages.findIndex((z) => z.ops.includes(row.op));
  return {
    ...spec,
    ...row,
    n: i + 1,
    s: s < 0 ? defaultStage : s,
    label: spec.label || op_names[row.op] || row.op,
  };
});
if (ops.some((o) => o.s === defaultStage))
  stages.push({
    label: stages.length ? '其他' : '计算',
    color: '#346bd4',
    ops: ops.filter((o) => o.s === defaultStage).map((o) => o.op),
  });
const op = (n) => ops[n - 1],
  id = (n) => (n ? '#' + String(n).padStart(2, '0') : '同步');
const stage = (n) => (n ? stages[op(n).s] : { color: '#96703c', label: '控制 / 同步' });
const col = (n) =>
  n && op(n).s === defaultStage && /^#[a-f0-9]{6}$/i.test(op(n).color) ? op(n).color : stage(n).color;
const nameOf = (n) => op(n)?.label || '控制 / 同步';
const label = (n) => (n ? id(n) + ' ' + nameOf(n) : '控制 / 同步');
const dot = (n) => '<i class="dot" style="--c:' + col(n) + '"></i>';
const badge = (n) => '<span class="badge" style="--c:' + col(n) + '">' + id(n) + '</span>';
const chip = (n) =>
  '<span class="chip" style="--c:' + col(n) + '">' + badge(n) + esc(clip(nameOf(n), 22)) + '</span>';
const btn = (attrs, text, cls = '') => '<button class="' + cls + '" ' + attrs + '>' + text + '</button>';
const nodeBtn = (n) => btn('data-n="' + n + '"', dot(n) + esc(label(n)), 'inline');
function buttons(key, val) {
  for (const el of $$('[data-' + key + ']')) {
    const active = el.dataset[key] === String(val);
    el.classList.toggle('on', active);
    el.setAttribute('aria-pressed', active);
  }
}
const mid = 'text-anchor="middle"',
  bold = ' font-weight="650"';
const box = (x, y, w, h, fill, r = 8, extra = '') =>
  '<rect x="' +
  x +
  '" y="' +
  y +
  '" width="' +
  w +
  '" height="' +
  h +
  '" fill="' +
  fill +
  '" rx="' +
  r +
  '" ' +
  extra +
  '/>';
const txt = (x, y, text, size = 13, color = '#465f7d', extra = '') =>
  '<text x="' +
  x +
  '" y="' +
  y +
  '" font-size="' +
  size +
  '" fill="' +
  color +
  '" ' +
  extra +
  '>' +
  esc(text) +
  '</text>';
const sources = record(),
  sinks = record(),
  depByPair = new Map();
for (const o of ops) for (const key of o.outputs) sources[key] = o.n;
for (const o of ops)
  for (const key of o.inputs) {
    (sinks[key] ??= []).push(o.n);
    if (!sources[key]) continue;
    const a = sources[key],
      b = o.n,
      pair = a + '/' + b;
    if (!depByPair.has(pair)) depByPair.set(pair, { a, b, keys: [] });
    depByPair.get(pair).keys.push(key);
  }
const deps = [...depByPair.values()];
const logical = plan.clock === 'logical',
  ticks = plan.clock === 'estimated_cycles',
  rate = Number(plan.reference_frequency_mhz);
const clockLabel = logical
  ? '逻辑刻度'
  : plan.scenario === 'synthetic'
    ? '合成示例'
    : plan.scenario === 'opmodel'
      ? 'OpModel 估算'
      : '计划估算';
let unit = logical ? 'logical' : ticks && !rate ? 'cy' : 'us';
const unitText = () => ({ logical: '逻辑刻度', cy: '周期', us: 'μs' })[unit];
const scaled = (x) => (unit === 'cy' && !ticks ? x * rate : unit === 'us' && ticks ? x / rate : x);
const fmt = (x) => Number(x.toPrecision(7)).toLocaleString('en-US', { maximumFractionDigits: 9 });
function amount(x, digits = 3) {
  const v = scaled(x);
  return String(Number(v.toFixed(digits)) || Number(v.toPrecision(4)));
}
const tm = (x) => amount(x) + ' ' + unitText();
function interval(a, b) {
  const digits = clamp(1 - Math.floor(Math.log10(Math.abs(scaled(b - a)) || 1)), 3, 12);
  return '[' + amount(a, digits) + ', ' + amount(b, digits) + ') ' + unitText();
}
const [minTime, maxTime] = analysis.window;
const W = maxTime > minTime ? maxTime : minTime + 1,
  span = W - minTime;
const sourceTasks = new Map(),
  raw = new Map();
for (const task of plan.tasks) {
  sourceTasks.set(task.id, task);
  for (const inst of task.instances || []) for (const e of inst.events) raw.set(e.id, e);
}
const byCore = record(),
  byId = new Map(),
  byTask = new Map();
const events = analysis.events.map((e, i) => {
  const item = raw.get(e.id) || {},
    parent = sourceTasks.get(e.task);
  const keys =
    get(event_ops, e.id) ?? item.op_id ?? item.ops ?? (parent?.ops.length === 1 ? parent.ops : []);
  const ns = list(keys)
    .map((k) => number.get(k))
    .filter(Boolean);
  // A shared service still has compute owners. Keep every one of them.
  const n = ns[0] || 0;
  const ev = {
    ...e,
    i,
    n,
    ns,
    a: e.start,
    b: e.end,
    d: e.end - e.start,
    name: item.operation || e.id,
    item,
    before: new Set(),
    after: new Set(),
    lane: e.engine + (item.channel != null ? ' · ' + item.channel : ''),
  };
  byId.set(e.id, ev);
  (byCore[e.core] ??= []).push(ev);
  for (const k of [e.task, e.instance]) if (k && !byTask.has(k)) byTask.set(k, ev);
  return ev;
});
for (const rows of Object.values(byCore)) rows.sort((x, y) => x.a - y.a || x.b - y.b);
function connect(k, t) {
  const a = byId.get(k),
    b = byId.get(t);
  if (a && b) {
    a.after.add(b);
    b.before.add(a);
  }
}
for (const edge of plan.event_dependencies || []) connect(edge.src, edge.dst);
for (const e of events) for (const k of list(e.wait_for)) connect(k, e.id);
const physical = (u) => u === 'AIC' || u === 'AIV';
const coreName = (u, i) => (physical(u) ? u + i : u);
const capacity = { ...view.capacity };
for (const c of Object.keys(analysis.cores)) {
  if (/^(AIC|AIV)\d+$/.test(c))
    capacity[c.slice(0, 3)] = Math.max(capacity[c.slice(0, 3)] || 0, +c.slice(3) + 1);
}
const projection = analysis.operation_tasks || {};
const folded = new Map(),
  bySegment = new Map();
function addSegment(ns, z) {
  const n = ns[0] || 0;
  const { unit: u, start: a, end: b, first: lo, end_exclusive: hi } = z;
  const signature = JSON.stringify([u, ns, a, b, !!z.representative, z.control || '']);
  if (!folded.has(signature)) folded.set(signature, []);
  folded.get(signature).push({ lo, hi, n, ns, u, a, b, z });
  if (physical(u)) capacity[u] = Math.max(capacity[u] || 0, hi);
}
for (const z of analysis.task_instances)
  addSegment(
    z.op_ids.map((k) => number.get(k)),
    z
  );
for (const z of data.controls || []) addSegment([], z);
// Fold only adjacent equal-time ranges. Source task IDs and per-core bindings stay addressable.
const S = [];
for (const batch of folded.values()) {
  let last;
  for (const { lo, hi, n, ns, u, a, b, z } of batch.sort((x, y) => x.lo - y.lo)) {
    if (!last || last.hi !== lo) {
      last = { lo, hi, n, ns, u, a, b, rows: new Map(), cores: [], key: z.segment_id };
      S.push(last);
    }
    last.hi = hi;
    bySegment.set(z.segment_id, last);
    for (let i = lo; i < hi; i++) {
      last.cores.push(coreName(u, i));
      last.rows.set(coreName(u, i), z);
    }
  }
}
S.sort((x, y) => x.a - y.a || x.lo - y.lo);
S.forEach((z, i) => (z.i = i));
const segs = (n) => S.filter((s) => (n ? s.ns.includes(n) : !s.ns.length));
const opIds = (ns) => ns.map(id).join(' + ');
const segmentLabel = (s) =>
  s.ns.length > 1 ? opIds(s.ns) + ' · ' + s.ns.map(nameOf).join(' / ') : label(s.n);
const overlap = (e, a, b) =>
  e.a === e.b ? e.a >= a && (e.a < b || (e.a === b && b === W)) : e.a < b && e.b > a;
const hasEvent = (s, e) =>
  s &&
  s.rows.get(e.core)?.tasks.includes(e.task) &&
  (!e.ns.length || e.ns.some((n) => s.ns.includes(n))) &&
  (overlap(e, s.a, s.b) || (e.a === e.b && e.a === s.b));
const eventSegment = (e) => S.find((s) => hasEvent(s, e));
const coreRows = () => byCore[core] || [];
const linked = () => {
  const ns = focusOps();
  return focused ? coreRows().filter((e) => e.ns.some((n) => ns.includes(n))) : coreRows();
};
const selectedEvents = () => (part ? coreRows().filter((e) => hasEvent(part, e)) : linked());
const selectedRow = () => part?.rows.get(core);
const sourceIds = () => selectedRow()?.tasks || uniq(linked().map((e) => e.task));
const coreChoices = () =>
  !focused
    ? allCores
    : part
      ? part.cores
      : uniq(events.filter((e) => e.ns.includes(cur)).map((e) => e.core));
const allCores = Object.keys(byCore).sort((a, b) => a.localeCompare(b, 'en', { numeric: true }));
const handoffs = events
  .filter((e) => list(e.wait_for).some((k) => byId.get(k)?.core !== e.core))
  .sort((a, b) => list(b.wait_for).length - list(a.wait_for).length);
let focused = false,
  focusKind = '';
let cur = 0,
  part = null,
  core = '',
  event = null,
  phase = -1,
  tensor = '',
  scale = 1;
let range2 = [minTime, W],
  range3 = [minTime, W],
  l2 = 'all',
  l3 = 'part',
  cursor = minTime;
function focusOps() {
  if (!focused) return [];
  if (tensor) return uniq([sources[tensor], ...(sinks[tensor] || [])].filter(Boolean));
  if (focusKind === 'event') return event?.ns || [];
  if (focusKind === 'task') return part?.ns || [];
  return cur ? [cur] : [];
}
function focusLabel() {
  if (!focused) return '全局视图';
  if (tensor) return '张量 ' + tensor;
  const ns = focusOps();
  return ns.length > 1 ? opIds(ns) + ' · ' + (event?.name || '融合任务') : label(cur);
}
function focusChip() {
  const ns = focusOps();
  return ns.length > 1 || tensor
    ? '<b>' + esc(focusLabel()) + '</b>'
    : focused
      ? chip(cur)
      : '<b>全局视图</b>';
}
function resetSelection(full = false) {
  focused = false;
  focusKind = '';
  cur = 0;
  part = null;
  event = null;
  tensor = '';
  if (full) {
    phase = -1;
    scale = 0;
    $('#dagwin').scrollTo(0, 0);
    $('#search').value = '';
    $('#hits').hidden = true;
    setL2('all');
    setL3('all');
    cursor = minTime;
  } else {
    if (!['all', 'custom'].includes(l2)) l2 = 'custom';
    if (!['all', 'custom'].includes(l3)) l3 = 'custom';
  }
  if (full || !core) core = allCores.find((k) => byCore[k]?.length) || allCores[0] || '';
  render();
}
function windowOf(a, b, p = 0) {
  const width = clamp((b - a) * (1 + 2 * p), span / 1e6, span);
  const start = clamp((a + b - width) / 2, minTime, W - width);
  return [start, Math.min(W, start + width)];
}
function extent(rows, pad = 0) {
  if (!rows.length) return [minTime, W];
  let a = Infinity,
    b = -Infinity;
  for (const e of rows) {
    a = Math.min(a, e.a);
    b = Math.max(b, e.b);
  }
  return a === b ? windowOf(a - span * 0.02, b + span * 0.02) : windowOf(a, b, pad);
}
function setL2(m) {
  l2 = m;
  range2 = m === 'all' ? [minTime, W] : extent(m === 'brush' && part ? [part] : segs(cur), 0.12);
}
function setL3(m) {
  l3 = m;
  range3 =
    m === 'all'
      ? [minTime, W]
      : m === 'part' && part
        ? extent([part])
        : extent(m === 'op' ? linked() : selectedEvents(), 0.025);
}
function choose(n, s = undefined, c = '', ev = null, key = '') {
  focused = true;
  focusKind = key ? 'tensor' : ev ? 'event' : s ? 'task' : 'op';
  const lastCore = core;
  cur = n;
  part = s === undefined ? segs(n)[0] || null : s;
  const choices = coreChoices();
  core = c || (choices.includes(core) ? core : choices.find((k) => byCore[k]) || choices[0] || '');
  event = ev;
  tensor = key;
  if (phase >= 0 && !focusOps().some((x) => op(x)?.s === phase)) phase = -1;
  if (l2 !== 'custom') setL2(l2);
  if (l3 !== 'custom') setL3(l3);
  if (l3 === 'custom' && (lastCore !== core || (ev && !overlap(ev, ...range3)))) setL3('all');
  cursor = ev?.a ?? (part ? (part.a + part.b) / 2 : (linked()[0]?.a ?? range3[0]));
  render();
}
function selectEvent(e) {
  if (!e) return;
  const seg = eventSegment(e);
  choose(e.n, seg || null, e.core, e);
}
function linkBar() {
  const who = !focused
    ? '选择运算、任务或事件查看关联'
    : part
      ? (part.ns.length > 1 ? '融合 · ' : '') + rangeName(part)
      : '无独立任务区间';
  const jump = (key, text) => btn('data-go="' + key + '"', text, 'inline');
  $('#linkbar').style.setProperty('--c', focused ? col(cur) : '#087c76');
  $('#linkbar').innerHTML =
    focusChip() +
    '<code class="muted">' +
    esc(
      focusOps()
        .map((n) => op(n).op)
        .join(' · ')
    ) +
    '</code><span class="hr"></span><span class="muted">' +
    esc(who) +
    '</span><span class="viewTag">' +
    clockLabel +
    '</span><div class="push"></div>' +
    jump('L1', '定位 DAG') +
    jump('L2', '核间调度') +
    jump('L3', esc(core || '核内') + ' 流水') +
    jump('spec', 'Tiling ↘') +
    (focused ? btn('data-copy="id"', '复制编号') : '');
}
function intro() {
  $('.hero h1').textContent = plan.title;
  $('.hero .case').textContent = template + ' · ' + revision;
  $('#modelTag').textContent = clockLabel;
  $('.hero p').textContent = view.spec || plan.when;
  const counts = ['AIC', 'AIV']
    .filter((k) => capacity[k])
    .map((k) =>
      view.capacity?.[k]
        ? capacity[k] + ' ' + k
        : Object.keys(analysis.cores).filter((c) => c.startsWith(k)).length + ' ' + k + ' 可见'
    );
  $('.metrics').innerHTML =
    '<div>' +
    (plan.schedule_contract?.coverage === 'partial' ? '样本跨度' : '执行跨度') +
    '<b id="spanMetric"></b></div><div>硬件容量<b>' +
    esc(counts.join(' + ') || '未声明') +
    '</b></div><div>运算 / 核内事件<b>' +
    ops.length +
    ' / ' +
    fmt(events.length) +
    '</b></div>';
  $('#L1 .cap').textContent = ops.length + ' 个运算 · ' + Object.keys(tensors).length + ' 个张量';
  $('#boundary').textContent = [
    view.caption,
    analysis.scope,
    rate && !logical ? rate + ' MHz' : '',
    '区间左闭右开',
  ]
    .filter(Boolean)
    .join(' · ');
  for (const el of $$('.units')) el.hidden = logical || !rate;
}
function render() {
  hideTip();
  buttons('unit', unit);
  $('#spanMetric').textContent = tm(maxTime - minTime);
  for (const el of $$('[data-l2]:not([data-l2="all"]),[data-l3]:not([data-l3="all"])'))
    el.disabled = !focused;
  dag();
  linkBar();
  macro();
  micro();
  evInfo();
  inspect();
}
