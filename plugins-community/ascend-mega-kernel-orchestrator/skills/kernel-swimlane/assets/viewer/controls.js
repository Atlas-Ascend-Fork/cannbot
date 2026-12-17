/*
This program is free software, you can redistribute it and/or modify it under the terms and conditions of
CANN Open Software License Agreement Version 2.0 (the "License").
Please refer to the License for details. You may not use this file except in compliance with the License.
THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
See LICENSE in the root of the software repository for the full text of the License.
*/
let noticeTimer;
function toast(text) {
  $('#toast').textContent = text;
  $('#toast').hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => ($('#toast').hidden = true), 3200);
}
function popup(title, html) {
  $('#dialogtitle').textContent = title;
  $('#dialogbody').innerHTML = html;
  if (!$('#overlay').open) $('#overlay').showModal();
}
function tip(e, html) {
  const node = $('#tip');
  node.innerHTML = html;
  node.hidden = false;
  node.style.left = clamp(e.clientX + 16, 4, innerWidth - node.offsetWidth - 10) + 'px';
  node.style.top =
    clamp(
      e.clientY + node.offsetHeight + 24 > innerHeight
        ? e.clientY - node.offsetHeight - 14
        : e.clientY + 16,
      4,
      innerHeight - node.offsetHeight - 5
    ) + 'px';
}
function hideTip() {
  $('#tip').hidden = true;
}
function go(key) {
  if ($('.max') && $('.max').id !== key) toggleMax($('.max').id);
  if (key === 'L1' && focused && !dagSelection()) {
    phase = -1;
    dag();
  }
  $('#' + key).scrollIntoView({ block: 'start' });
  if (key === 'L1' && focused)
    $('.node[data-n="' + cur + '"]')?.scrollIntoView({ block: 'nearest', inline: 'center' });
}
function toggleMax(key) {
  $('#' + key).classList.toggle('max');
  if (key === 'L2') macro();
  if (key === 'L3') micro();
}
const catalog = [];
for (const o of ops) catalog.push([o.op, label(o.n), o.op_type || '', o.n]);
for (const [k, t] of Object.entries(tensors)) catalog.push([k, t.name || t.label || k, '张量']);
for (const c of allCores) catalog.push([c, c, '物理核']);
for (const task of plan.tasks) catalog.push([task.id, task.phase, '任务']);
for (const e of events) catalog.push([e.id, e.name, e.core]);
function lookup() {
  const q = $('#search').value.trim().toLowerCase();
  const hits = [];
  for (const [i, [key, title, desc, n]] of catalog.entries()) {
    if (
      /^#?\d+$/.test(q)
        ? n !== Number(q.replace('#', ''))
        : ![key, title, desc].join(' ').toLowerCase().includes(q)
    )
      continue;
    hits.push(
      btn(
        'data-found="' + i + '"',
        (n ? badge(n) : '') +
          esc(clip(title, 24)) +
          '<span class="push"></span><code>' +
          esc(clip(key, 34)) +
          '</code>'
      )
    );
    if (hits.length >= 60) break;
  }
  $('#hits').innerHTML = hits.join('') || '<span class="muted">没有匹配项</span>';
  $('#hits').hidden = false;
}
function pickTensor(k) {
  if (tensor === k) return resetSelection(false);
  const n = sources[k] || sinks[k]?.[0];
  if (!n) {
    toast('该张量没有关联运算');
    return;
  }
  phase = -1;
  choose(n, undefined, '', null, k);
}
function navigate(value, jump = false) {
  const pre = template + '/' + revision + '/';
  if (!value || value === 'template=' + template) return;
  const key = value.startsWith(pre) ? value.slice(pre.length) : value;
  // A task ID refers to its assignment, not the first event on that core.
  const s =
    bySegment.get(key) ||
    (sourceTasks.has(key) && S.find((z) => [...z.rows.values()].some((r) => r.tasks.includes(key))));
  if (s) {
    choose(s.n, s);
    if (jump) go('L2');
    return;
  }
  const e = byId.get(key) || byTask.get(key) || byCore[key]?.[0];
  if (e) {
    selectEvent(e);
    if (jump) go('L3');
    return;
  }
  if (number.has(key)) choose(number.get(key));
  else if (get(tensors, key)) pickTensor(key);
  else {
    toast('未找到匹配的模板、修订或对象');
    return;
  }
  if (jump) go('L1');
}
function restoreView() {
  $('#hits').hidden = true;
  $('#search').value = '';
  if ($('.max')) toggleMax($('.max').id);
  resetSelection(true);
}
function pickTask(s, c = '') {
  if (focusKind === 'task' && part === s && (!c || c === core)) return resetSelection(false);
  choose(s.n, s, c);
}
function pickEvent(e) {
  if (event === e) return resetSelection(false);
  selectEvent(e);
}
function click(e) {
  hideTip();
  if (!e.target.closest('#lookup')) $('#hits').hidden = true;
  const el = e.target.closest('button,[data-go],.node,[data-ten]');
  if (!el) {
    if (focused && e.target.closest('#dagwin')) resetSelection(false);
    return;
  }
  const d = el.dataset;
  if (el.id === 'resetView') restoreView();
  else if (d.go) go(d.go);
  else if (d.close) $('#overlay').close();
  else if (d.found !== undefined) {
    $('#hits').hidden = true;
    $('#search').value = '';
    $('#search').blur();
    navigate(catalog[+d.found][0], true);
  } else if (d.n) {
    const node = el.matches('.node');
    if (node && e.detail === 2) {
      choose(+d.n);
      go('L2');
    } else if (node && focusKind === 'op' && !tensor && cur === +d.n) {
      resetSelection(false);
    } else choose(+d.n);
  } else if (d.phase !== undefined) {
    phase = phase === +d.phase ? -1 : +d.phase;
    if (focused && phase >= 0 && !focusOps().some((n) => op(n)?.s === phase)) resetSelection(false);
    else {
      dag();
      inspect();
    }
  } else if (d.ten) pickTensor(d.ten);
  else if (d.dz) {
    const fit = Math.min(
      1,
      $('#dagwin').clientWidth / Math.max(1, $('#dag svg').viewBox.baseVal.width * 0.8)
    );
    scale =
      d.dz === 'fit' ? 0 : clamp((scale || fit) * (d.dz === 'in' ? 1.24 : 1 / 1.24), Math.min(0.7, fit), 4);
    dag();
    if (!scale) $('#dagwin').scrollTo(0, 0);
  } else if (d.max) toggleMax(d.max);
  else if (d.copy) copyRef(d.copy);
  else if (d.unit) {
    unit = d.unit;
    render();
  } else if (d.l2) {
    setL2(d.l2);
    macro();
  } else if (d.l3) {
    setL3(d.l3);
    micro();
    evInfo();
  } else if (d.part !== undefined) {
    pickTask(S[+d.part]);
  } else if (d.zoom) {
    const [k, dir] = d.zoom.split(':');
    zoom(+k, dir);
  } else if (d.exportSvg) downloadSvg(d.exportSvg);
  else if (d.evclear) {
    if (event?.ns.length === 1) choose(event.ns[0], undefined, core);
    else if (part) choose(part.n, part, core);
    else resetSelection(false);
  } else if (d.coverage)
    popup(
      '任务边界与覆盖',
      get(projection, op(cur)?.op)
        .coverage_notes.map((x) => '<p>' + esc(x) + '</p>')
        .join('')
    );
  else if (d.list) popup(core + ' · 全核事件', eventList(coreRows()));
  else if (d.ev !== undefined) {
    if ($('#overlay').open) $('#overlay').close();
    selectEvent(events[+d.ev]);
  } else if (el.id === 'track') popup('跨核等待与发布信号', eventList(handoffs));
  else if (el.id === 'about') about();
}
function onKey(e) {
  if (e.key === 'Escape') {
    if ($('#overlay').open) return;
    if (!$('#hits').hidden) {
      $('#hits').hidden = true;
      $('#search').blur();
    } else restoreView();
    return;
  }
  if (e.key === '/' && e.target !== $('#search') && !$('#overlay').open) {
    e.preventDefault();
    $('#search').focus();
  }
  if (e.key !== 'Enter' && e.key !== ' ') return;
  if (e.target === $('#search')) {
    if (e.key === 'Enter') $('#hits button')?.click();
    return;
  }
  const d = e.target.dataset;
  if (d?.s != null) {
    e.preventDefault();
    pickTask(S[+d.s]);
  } else if (d?.e != null) {
    e.preventDefault();
    pickEvent(events[+d.e]);
  } else if (e.target.matches('g[data-ten],.node,a[data-go]')) {
    e.preventDefault();
    e.target.dispatchEvent(new MouseEvent('click', { bubbles: true }));
  }
  // Rendering replaces SVG elements. Keep keyboard focus on the same object.
  if (!e.target.isConnected && d) {
    const key = ['s', 'e', 'n', 'ten'].find((k) => d[k] != null);
    if (key) $('g[data-' + key + '="' + CSS.escape(d[key]) + '"]')?.focus({ preventScroll: true });
  }
}
function wireTimeline(k) {
  const el = area(k);
  let drag = null;
  function locate(e) {
    const r = el.querySelector('svg').getBoundingClientRect(),
      p = xy[k];
    const x = ((e.clientX - r.left) * p.w) / r.width,
      y = ((e.clientY - r.top) * p.h) / r.height;
    return { x, y, t: clamp(p.a + (x - left) * p.step, p.a, p.b), p };
  }
  function pointed(s, y) {
    const band = xy[2].bands.get(s.u);
    return coreName(s.u, clamp(Math.floor((y - band.y) / band.row), s.lo, s.hi - 1));
  }
  listen(el, 'pointerdown', (e) => {
    if (e.button !== 0) return;
    const { x, y, t, p } = locate(e);
    if (x < left || x > p.w - right || y < axisTop) return;
    const target = e.target.closest('[data-e],[data-s]') || el;
    drag = { t, x, a: p.a, b: p.b, target, pan: e.shiftKey };
    el.setPointerCapture(e.pointerId);
    hideTip();
  });
  listen(el, 'pointermove', (e) => {
    const { x, y, t, p } = locate(e);
    if (drag) {
      if (e.pointerType === 'touch') return;
      if (drag.pan) {
        const dt = (drag.x - x) * p.step;
        setWindow(k, drag.a + dt, drag.b + dt);
      } else {
        const rect = el.querySelector('.brush');
        rect.setAttribute('x', Math.min(x, drag.x));
        rect.setAttribute('width', Math.abs(x - drag.x));
        rect.setAttribute('visibility', 'visible');
      }
      return;
    }
    if (x < left || x > p.w - right || y < axisTop) {
      hideTip();
      moveCursor(cursor);
      return;
    }
    moveCursor(t);
    const d = e.target.closest('[data-e],[data-s]')?.dataset;
    let html = '<b>' + tm(t) + '</b>';
    if (d?.s != null) {
      const s = S[+d.s],
        c = pointed(s, y);
      html =
        '<b>' +
        dot(s.n) +
        esc(segmentLabel(s) + ' · ' + c) +
        '</b><span>' +
        esc(rangeName(s)) +
        '</span><span>' +
        interval(s.a, s.b) +
        ' · ' +
        tm(s.b - s.a) +
        '</span>点击查看对应流水';
    } else if (d?.e != null) {
      const v = events[+d.e];
      html =
        '<b>' +
        esc(v.id) +
        '</b><span>' +
        esc([v.lane, v.name, ...v.ns.map(label)].join(' · ')) +
        '</span>' +
        interval(v.a, v.b) +
        ' · ' +
        tm(v.d);
    }
    tip(e, html);
  });
  listen(el, 'pointerup', (e) => {
    if (!drag) return;
    const start = drag;
    drag = null;
    const { x, y, t } = locate(e),
      d = start.target.dataset;
    el.querySelector('.brush').setAttribute('visibility', 'hidden');
    hideTip();
    if (start.pan || (e.pointerType === 'touch' && Math.abs(x - start.x) > 5)) return;
    if (Math.abs(x - start.x) > 5) setWindow(k, Math.min(start.t, t), Math.max(start.t, t));
    else if (d.s != null) {
      const s = S[+d.s];
      pickTask(s, pointed(s, y));
      cursor = t;
      moveCursor(t);
    } else if (d.e != null) pickEvent(events[+d.e]);
    else if (focused) resetSelection(false);
  });
  listen(el, 'pointercancel', () => {
    drag = null;
    el.querySelector('.brush')?.setAttribute('visibility', 'hidden');
  });
  listen(el, 'pointerleave', () => {
    hideTip();
    if (!drag) moveCursor(cursor);
  });
  listen(el, 'dblclick', () => {
    if (k === 2) {
      setL2('all');
      macro();
    } else {
      setL3(focused ? 'part' : 'all');
      micro();
      evInfo();
    }
    hideTip();
  });
}
function nav() {
  hideTip();
  let key = 'L1';
  for (const id of ['L2', 'L3', 'spec'])
    if ($('#' + id).getBoundingClientRect().top < innerHeight * 0.4) key = id;
  if (scrollY + innerHeight >= document.documentElement.scrollHeight - 2) key = 'spec';
  for (const a of $$('nav [data-go]')) a.classList.toggle('on', a.dataset.go === key);
}
function startViewer() {
  intro();
  listen(root, 'click', click);
  listen(document, 'keydown', onKey);
  listen($('#search'), 'focus', lookup);
  listen($('#search'), 'input', lookup);
  listen($('#core'), 'change', (e) => {
    const c = e.target.value,
      mode = l3;
    if (!focused) {
      core = c;
      render();
      return;
    }
    if (part?.rows.has(c)) choose(cur, focusKind === 'task' ? part : undefined, c, null, tensor);
    else if (coreChoices().includes(c)) choose(cur, null, c, null, tensor);
    else if (byCore[c]?.length) selectEvent(byCore[c][0]);
    if (mode === 'all' || mode === 'op') {
      setL3(mode);
      micro();
      evInfo();
    }
  });
  listen($('#dag'), 'pointermove', (e) => {
    const d = e.target.closest('.node,[data-ten]')?.dataset;
    if (d?.ten) {
      const t = tensors[d.ten];
      tip(
        e,
        '<b>' +
          esc(d.ten + ' · ' + (t.name || t.label || '')) +
          '</b><span>' +
          esc(
            [t.dtype, Array.isArray(t.shape) ? t.shape.join(' × ') : t.shape, t.storage]
              .filter(Boolean)
              .join(' · ')
          ) +
          '</span>'
      );
      return;
    }
    if (!d?.n) {
      hideTip();
      return;
    }
    const o = op(+d.n);
    tip(
      e,
      '<b>' +
        dot(o.n) +
        esc(label(o.n)) +
        '</b><span>' +
        esc(o.op + ' · ' + stage(o.n).label) +
        '</span><span>输入　' +
        esc(o.inputs.join(' · ')) +
        '</span><span>输出　' +
        esc(o.outputs.join(' · ')) +
        '</span>'
    );
  });
  listen($('#dag'), 'pointerleave', hideTip);
  for (const k of [2, 3]) wireTimeline(k);
  listen(window, 'scroll', nav, { passive: true });
  listen(window, 'resize', () => {
    macro();
    micro();
  });
  resetSelection(true);
  nav();
  const dispose = () => {
    clearTimeout(noticeTimer);
    abort.abort();
  };
  dispose.navigate = navigate;
  try {
    navigate(decodeURIComponent(location.hash.slice(1)));
  } catch (err) {
    toast('链接格式不正确');
  }
  return dispose;
}
