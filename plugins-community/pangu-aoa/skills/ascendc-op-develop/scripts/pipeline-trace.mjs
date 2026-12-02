// -----------------------------------------------------------------------------------------------------------
// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.
// -----------------------------------------------------------------------------------------------------------

// A5 PipeTimeline BIU decoder. Protocol checked against msOpProf 884ac969.
// This module performs no device execution and never rewrites input evidence.
import fs from 'node:fs';
import path from 'node:path';
import {createHash} from 'node:crypto';

export const digest = value => createHash('sha256').update(value).digest('hex');
const pipes = ['SCALAR', 'VECTOR', 'CUBE', 'MTE1', 'MTE2', 'MTE3', 'FIXP'];
const markPipes = {0:'SCALAR', 1:'VECTOR', 2:'CUBE', 3:'MTE1', 4:'MTE2', 5:'MTE3', 10:'FIXP'};
const bufferSize = 2 * 1024 * 1024;
const endSequence = [0xd88, 0xd99, 0xdaa, 0xdbb, 0xdcc, 0xddd, 0xdee, 0xdff];

export function csvRows(text) {
  const rows = []; let row = [], field = '', quoted = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (ch === '"') {
      if (quoted && text[i + 1] === '"') { field += '"'; i++; }
      else quoted = !quoted;
    } else if (!quoted && (ch === ',' || ch === '\n')) {
      row.push(field.replace(/\r$/, '')); field = '';
      if (ch === '\n') { if (row.some(Boolean)) rows.push(row); row = []; }
    } else field += ch;
  }
  if (quoted) throw Error('Unclosed CSV quote');
  if (field || row.length) { row.push(field.replace(/\r$/, '')); rows.push(row); }
  return rows;
}

// Directory must identify exactly one capture, not multiple application replays.
export function locateCapture(input) {
  const found = [];
  function visit(dir) {
    if (fs.existsSync(path.join(dir, 'trace.json'))) { found.push(dir); return; }
    for (const entry of fs.readdirSync(dir, {withFileTypes:true}))
      if (entry.isDirectory()) visit(path.join(dir, entry.name));
  }
  visit(path.resolve(input));
  if (found.length !== 1) throw Error(`Expected one capture; found ${found.length}. Select an OPPROF leaf.`);
  return found[0];
}

export function readCapture(directory, config) {
  if (config.format !== 'a5-biu-v1') throw Error('Only the verified a5-biu-v1 format is supported');
  const report = locateCapture(directory);
  const traceBytes = fs.readFileSync(path.join(report, 'trace.json'));
  const basicBytes = fs.readFileSync(path.join(report, 'OpBasicInfo.csv'));
  const [headers, ...rows] = csvRows(basicBytes.toString('utf8'));
  if (rows.length !== 1) throw Error('Expected exactly one OpBasicInfo row');
  const basic = Object.fromEntries(headers.map((h, i) => [h, rows[0][i]]));
  const freqMHz = Number(basic['Current Freq']);
  if (!Number.isFinite(freqMHz) || freqMHz <= 0) throw Error('Missing/invalid Current Freq; do not assume 1650 MHz');
  if (config.freq_mhz !== undefined && config.freq_mhz !== freqMHz) throw Error('Configured frequency disagrees with OpBasicInfo');
  const files = fs.readdirSync(path.join(report, 'dump')).filter(n => /^timeline\.bin\.\d+$/.test(n))
    .sort((a,b) => Number(a.split('.').at(-1)) - Number(b.split('.').at(-1)));
  if (!files.length || files.some((f,i) => Number(f.split('.').at(-1)) !== i)) throw Error('Missing raw timeline files or numeric suffix gap');
  const channels = new Map(), rawFiles = [];
  for (const file of files) {
    const bytes = fs.readFileSync(path.join(report, 'dump', file));
    rawFiles.push({file, sha256:digest(bytes)});
    if (!bytes.length || bytes.length % (bufferSize + 8)) throw Error(`Partial raw block: ${file}`);
    for (let pos = 0; pos < bytes.length; pos += bufferSize + 8) {
      const core = bytes.readUInt16LE(pos), type = bytes.readUInt16LE(pos + 2), len = bytes.readUInt32LE(pos + 4);
      if (type > 2 || len > bufferSize || len % 4) throw Error(`Invalid raw header: ${file}:${pos}`);
      if (!len) continue;
      const pid = `core${core}.${['cubecore','veccore0','veccore1'][type]}`;
      if (!channels.has(pid)) channels.set(pid, {pid, cycle:0, parts:[], events:[], active:Array(7).fill(null), end:null});
      const c = channels.get(pid);
      for (let p = pos + 8; p < pos + 8 + len; p += 4) {
        const delta = bytes.readUInt16LE(p), info = bytes.readUInt16LE(p + 2), ctrl = info >> 12, state = info & 4095;
        if (ctrl === 14) {
          if (c.parts.length >= 4 || c.cycle) throw Error(`Repeated/late start counter: ${pid}`);
          c.parts.push(delta); continue;
        }
        if (c.parts.length !== 4) throw Error(`Missing start counter: ${pid}`);
        if (ctrl !== 15 && !(ctrl in markPipes)) throw Error(`Unknown BIU control ${ctrl}`);
        c.cycle += delta;
        if (!Number.isSafeInteger(c.cycle)) throw Error('Cycle accumulator exceeds safe integer range');
        if (ctrl === 15) {
          if (state > 127) throw Error('Unsupported pipe state bits');
          for (let i = 0; i < pipes.length; i++) {
            if (state & (1 << i)) { if (c.active[i] === null) c.active[i] = c.cycle; }
            else if (c.active[i] !== null) {
              c.events.push({pid, pipe:pipes[i], name:pipes[i], cycle:c.active[i], cycles:c.cycle - c.active[i]});
              c.active[i] = null;
            }
          }
        } else {
          // Match installed parser's end-marker trimming, including padded records.
          if (!endSequence.includes(state)) c.end = null;
          else if (state === endSequence[0]) c.end = {index:c.events.length, next:1};
          else if (c.end && c.end.next !== 8) {
            if (endSequence[c.end.next] === state) c.end.next++; else c.end = null;
          }
          c.events.push({pid, pipe:markPipes[ctrl], name:`MarkStamp${state}`, cycle:c.cycle, cycles:1});
        }
      }
    }
  }
  if (!channels.size) throw Error('Empty raw timeline');
  for (const c of channels.values()) {
    if (c.parts.length !== 4) throw Error(`Incomplete start counter: ${c.pid}`);
    c.start = c.parts.reduce((n, value, i) => n + (BigInt(value) << BigInt(i * 16)), 0n);
    if (c.end) c.events.length = c.end.index;
  }
  const minStart = [...channels.values()].reduce((n,c) => c.start < n ? c.start : n, [...channels.values()][0].start);
  const mode = config.json_timebase || 'channel_relative';
  if (!['channel_relative','start_counter_aligned','legacy_start_cycles'].includes(mode)) throw Error('Unsupported JSON timebase');
  const expected = new Map(), events = [];
  const key = (pid, pipe, name, ts, dur) => JSON.stringify([pid, pipe, name, ts, dur]);
  for (const c of channels.values()) {
    const offsetNs = Number(c.start - minStart);
    if (!Number.isSafeInteger(offsetNs)) throw Error('Unsafe start-counter difference');
    for (const e of c.events) {
      // A5 raw start is SYS_CNT at 1 GHz; BIU deltas use the reported core clock.
      const offsetCycles = mode === 'channel_relative' ? 0 : mode === 'legacy_start_cycles' ? offsetNs : offsetNs * freqMHz / 1000;
      const k = key(e.pid, e.pipe, e.name, Math.fround(Math.fround(e.cycle + offsetCycles) / freqMHz), Math.fround(Math.fround(e.cycles) / freqMHz));
      expected.set(k, (expected.get(k) || 0) + 1);
      events.push({...e, ts:e.cycle / freqMHz + offsetNs / 1000, dur:e.cycles / freqMHz});
    }
  }
  const json = JSON.parse(traceBytes);
  if (!Array.isArray(json.traceEvents)) throw Error('Missing traceEvents');
  const exported = json.traceEvents.filter(e => e.ph === 'X');
  let unmatched = 0;
  for (const e of exported) {
    if (![e.ts,e.dur].every(x => Number.isFinite(x) && x >= 0)) throw Error('Invalid JSON event time');
    const k = key(e.pid,e.tid,e.name,e.ts,e.dur);
    if (!expected.get(k)) unmatched++; else expected.set(k,expected.get(k)-1);
  }
  const fingerprint = {trace_sha256:digest(traceBytes), basic_sha256:digest(basicBytes), raw_files:rawFiles};
  return {report, basic, freq_mhz:freqMHz, fingerprint,
    raw_json_match:unmatched === 0 && [...expected.values()].every(n => n === 0),
    unmatched_json:unmatched, unmatched_raw:[...expected.values()].reduce((a,b)=>a+b,0), events,
    channels:[...channels.values()].map(c=>({pid:c.pid,start_counter:String(c.start),offset_ns:Number(c.start-minStart),
      unclosed_pipes:pipes.filter((p,i)=>p!=='SCALAR' && c.active[i]!==null)}))};
}

export function union(intervals) {
  const result = [];
  for (const [s,e] of intervals.filter(([s,e])=>e>s).sort((a,b)=>a[0]-b[0])) {
    if (result.length && s <= result.at(-1)[1]) result.at(-1)[1] = Math.max(e,result.at(-1)[1]);
    else result.push([s,e]);
  }
  return result;
}
export const duration = intervals => intervals.reduce((sum,[s,e])=>sum+e-s,0);
export function intersection(a,b) {
  const result=[]; let i=0,j=0;
  while(i<a.length && j<b.length) {
    const s=Math.max(a[i][0],b[j][0]), e=Math.min(a[i][1],b[j][1]);
    if(e>s)result.push([s,e]);
    if(a[i][1]<b[j][1])i++;else j++;
  }
  return result;
}
