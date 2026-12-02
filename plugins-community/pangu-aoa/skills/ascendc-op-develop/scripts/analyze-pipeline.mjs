#!/usr/bin/env node
// -----------------------------------------------------------------------------------------------------------
// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.
// -----------------------------------------------------------------------------------------------------------

// Offline analysis; collection commands and optional clock instrumentation are documented separately.
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {isDeepStrictEqual} from 'node:util';
import {readCapture, union, duration, intersection, digest} from './pipeline-trace.mjs';

const trackKey = x => `${x.pid}/${x.pipe}`;
const finitePositive = x => Number.isFinite(x) && x > 0;
function selector(s) {
  if (!s || typeof s.pid !== 'string' || typeof s.pipe !== 'string' || !Number.isInteger(s.mark) || s.mark < 0 || s.mark > 1023)
    throw Error('Marker selector requires pid, pipe and unique mark in 0..1023');
}
function matching(events,s) { selector(s); return events.filter(e=>e.pid===s.pid && e.pipe===s.pipe && e.name===`MarkStamp${s.mark}`); }
function expandHandoffs(items=[]) {
  return items.flatMap(h=>{
    if (!h.rounds) return [h];
    const {start,count}=h.rounds;
    if (!Number.isInteger(start)||start<0||!Number.isInteger(count)||count<1||count>1024) throw Error('Invalid handoff rounds');
    return Array.from({length:count},(_,i)=>({...h,id:`${h.id||'handoff'}:${start+i}`,round:start+i,
      producer:{...h.producer,mark:h.producer.base+start+i}, consumer:{...h.consumer,mark:h.consumer.base+start+i}}));
  });
}

export function analyzeCapture(capture, config, {clocks=null, history=null}={}) {
  if(config.schema_version!==1 || typeof config.case_id!=='string' || !config.case_id.trim()) throw Error('Contract requires schema_version=1 and case_id');
  if(history && (history.schema_version!==1 || history.case_id!==config.case_id || typeof history.clock_required!=='boolean')) throw Error('Integrity state does not belong to this case');
  const reasons=[],missing=[],checks={};
  const reject=(code,detail)=>reasons.push({code,detail});
  const insufficient=(code,detail)=>missing.push({code,detail});
  if(!capture.raw_json_match)reject('raw_json_mismatch',{json:capture.unmatched_json,raw:capture.unmatched_raw});
  if(capture.loss_reports?.length)reject('collection_data_loss_reported',capture.loss_reports);
  if(capture.channels.some(c=>c.unclosed_pipes.length))reject('unclosed_busy_interval',capture.channels.filter(c=>c.unclosed_pipes.length));
  if(!capture.events.length)reject('empty_trace');
  if(!config.expected?.kernel || config.expected?.device===undefined)throw Error('expected.kernel and expected.device must bind the capture target');
  for(const [field,key]of [['kernel','Op Name'],['device','Device Id'],['op_type','Op Type'],['block_dim','Block Dim'],['mix_block_dim','Mix Block Dim']])
    if(config.expected[field]!==undefined && String(config.expected[field])!==capture.basic[key])reject('capture_identity_mismatch',{field,expected:config.expected[field],actual:capture.basic[key]});
  if(!(Number(capture.basic['Task Duration(us)'])>0))reject('invalid_task_duration');
  if(!Array.isArray(config.groups)||!config.groups.length)throw Error('Define physical C/V groups explicitly');
  const tracks=[],groupIds=new Set();
  for(const g of config.groups) {
    if(!g.id||groupIds.has(g.id)||g.cube?.pipe!=='CUBE'||!Array.isArray(g.vectors)||!g.vectors.length||g.vectors.some(v=>v.pipe!=='VECTOR'))throw Error('Invalid/duplicate group; require CUBE and VECTOR tracks');
    const physical=/^core(\d+)\.cubecore$/.exec(g.cube.pid);
    if(!physical||g.vectors.some(v=>!['0','1'].some(sub=>v.pid===`core${physical[1]}.veccore${sub}`)))throw Error('Group must pair one physical AIC with its own AIV channels');
    groupIds.add(g.id);tracks.push(g.cube,...g.vectors);
  }
  if(tracks.some(t=>typeof t.pid!=='string')||new Set(tracks.map(trackKey)).size!==tracks.length)throw Error('Group tracks must be explicit and disjoint');
  const pids=[...new Set(tracks.map(t=>t.pid))];
  if(capture.channels.some(c=>!pids.includes(c.pid)) || pids.some(pid=>!capture.channels.some(c=>c.pid===pid)))reject('channel_mapping_mismatch',{expected:pids,actual:capture.channels.map(c=>c.pid)});
  const busy=capture.events.filter(e=>!e.name.startsWith('MarkStamp'));
  checks.counts=[];
  for(const t of tracks) {
    const rules=(config.counts||[]).filter(c=>trackKey(c)===trackKey(t));
    if(rules.length!==1){insufficient('expected_count_missing',t);continue;}
    if(!Number.isInteger(rules[0].count)||rules[0].count<0)throw Error('Expected counts must be nonnegative integers');
    const actual=busy.filter(e=>e.pid===t.pid&&e.pipe===t.pipe).length;
    checks.counts.push({...t,expected:rules[0].count,actual});
    if(actual!==rules[0].count)reject('busy_count_mismatch',checks.counts.at(-1));
  }
  let contradiction=false;
  const handoffs=expandHandoffs(config.handoffs),directions=new Set();checks.handoffs=[];
  for(const h of handoffs) {
    selector(h.producer);selector(h.consumer);
    if([h.producer,h.consumer].some(s=>s.pipe==='SCALAR'||!pids.includes(s.pid))||h.producer.pid===h.consumer.pid)throw Error('Handoffs must connect selected different cores on completion pipes, not SCALAR issue');
    const ps=matching(capture.events,h.producer),cs=matching(capture.events,h.consumer);
    if(ps.length!==1||cs.length!==1){reject('missing_or_duplicate_handoff',{id:h.id,producer_count:ps.length,consumer_count:cs.length});continue;}
    const slack=(cs[0].ts-ps[0].ts)*1000;
    checks.handoffs.push({id:h.id,producer:h.producer,consumer:h.consumer,slack_ns:slack});
    directions.add(`${h.producer.pid}>${h.consumer.pid}`);
    if(slack<0){contradiction=true;reject('cross_core_time_contradiction',checks.handoffs.at(-1));}
  }
  const clockRequired=Boolean(history?.clock_required||contradiction||config.require_clock===true);
  const clockRequested=clockRequired||clocks!==null;
  for(const g of config.groups)for(const v of g.vectors) {
    const forward=directions.has(`${g.cube.pid}>${v.pid}`),back=directions.has(`${v.pid}>${g.cube.pid}`);
    if(clockRequested ? !(forward||back) : !(forward&&back))
      insufficient('handoff_coverage_missing',{cube:g.cube.pid,vector:v.pid,required:clockRequested?'one direction plus independent clock':'both directions'});
  }
  checks.intervals=[];
  for(const interval of config.intervals||[]) {
    selector(interval.begin);selector(interval.end);
    if(trackKey(interval.begin)!==trackKey(interval.end))throw Error('Local interval endpoints must use one core and pipe');
    const a=matching(capture.events,interval.begin),b=matching(capture.events,interval.end);
    if(a.length!==1||b.length!==1||b[0].ts<a[0].ts){reject('invalid_local_interval',interval.id);continue;}
    checks.intervals.push({id:interval.id,pipe:trackKey(interval.begin),observed_us:b[0].ts-a[0].ts,interpretation:'Marker bracket, not pure stall cycles; invalid capture cannot certify this duration.'});
  }
  let clockFailed=false;
  if(clockRequested) {
    if(!clocks)insufficient('independent_clock_required','Capture fresh sparse SYS_CNT anchors; do not repair or shift the rejected trace.');
    else {
      const cr=checkClocks(capture,clocks,config,pids);
      checks.clock=cr;
      for(const error of cr.errors)reject(error.code,error.detail);
      clockFailed=cr.errors.length>0;
    }
  }
  const needsClock=clockRequired||clockFailed;
  const qualified=reasons.length===0&&missing.length===0;
  const window=config.window_us||capture.events.reduce(([a,b],e)=>[Math.min(a,e.ts),Math.max(b,e.ts+e.dur)],[Infinity,-Infinity]);
  if(!Array.isArray(window)||window.length!==2||!window.every(Number.isFinite)||window[0]<0||window[1]<=window[0])throw Error('Invalid window_us');
  const ranges=t=>union(busy.filter(e=>e.pid===t.pid&&e.pipe===t.pipe).map(e=>[Math.max(window[0],e.ts),Math.min(window[1],e.ts+e.dur)]));
  // Do not emit even an attractive raw intersection on rejected captures.
  const overlap=qualified?config.groups.map(g=>{
    const cube=ranges(g.cube),vector=union(g.vectors.flatMap(ranges)),both=intersection(cube,vector);
    return {group:g.id,window_us:window,cube_busy_us:duration(cube),vector_union_busy_us:duration(vector),
      simultaneous_busy_us:duration(both),segments_us:both,
      cube_busy_fraction:duration(cube)?duration(both)/duration(cube):null,
      vector_busy_fraction:duration(vector)?duration(both)/duration(vector):null};
  }):null;
  const state={schema_version:1,case_id:config.case_id,clock_required:needsClock,
    incident_captures:[...new Set([...(history?.incident_captures||[]),...(contradiction||clockFailed?[capture.fingerprint.trace_sha256]:[])])]};
  return {schema_version:1,tool:'ascendc-pipeline-analysis',case_id:config.case_id,
    status:qualified?'qualified':reasons.length?'rejected':'insufficient_evidence',
    evidence_level:qualified?(clockRequested?'independent_clock_checked':'causal_screened'):'untrusted',
    scope:'This capture and declared mapping/checks only. Sparse checks are not a proof of every event; instrumented overlap is not production overlap or performance gain.',
    capture:{...capture.fingerprint,metadata:capture.basic,collection_log:capture.collection_log||null},clock_required:needsClock,
    checks,reasons,missing_evidence:missing,overlap,state,
    next_action:contradiction||clockFailed?'Keep raw evidence. Check marker generation/pipe and disassembly, then recollect with sparse independent clocks.':
      clockRequired&&!clocks?'Recollect with independent clocks and keep this case state.':qualified?'Use this capture for the stated mechanism; validate gains with uninstrumented paired timing.':'Supply missing capture/contract evidence or recollect; no overlap conclusion.'};
}

export function checkClocks(capture,clocks,config,pids) {
  const errors=[],rows=[],groups=new Map(),usedMarkers=new Set();const error=(code,detail)=>errors.push({code,detail});
  if(clocks.schema_version!==1||clocks.case_id!==config.case_id||!isDeepStrictEqual(clocks.capture,capture.fingerprint)) {
    error('clock_capture_binding_mismatch','Require exact trace/basic/raw SHA-256 fingerprint from this capture.');return {rows,errors};
  }
  const policy=config.clock_policy;
  if(!policy||!finitePositive(policy.max_absolute_residual_ns)||!finitePositive(policy.max_cross_core_spread_ns))throw Error('Clock checks require explicit, justified clock_policy thresholds');
  if(clocks.system_counter_hz!==1e9)throw Error('Verified A5 SYS_CNT contract requires 1 GHz');
  if(!Array.isArray(clocks.anchors)||!clocks.anchors.length){error('clock_anchors_missing');return {rows,errors};}
  for(const anchor of clocks.anchors) {
    selector(anchor.before);selector(anchor.after);
    if(anchor.before.pipe!=='SCALAR'||anchor.after.pipe!=='SCALAR'||anchor.before.pid!==anchor.after.pid||!pids.includes(anchor.before.pid))throw Error('Clock anchors must bracket SYS_CNT on one selected SCALAR core');
    const markerKeys=[anchor.before,anchor.after].map(s=>`${s.pid}/${s.mark}`);
    if(markerKeys[0]===markerKeys[1]||markerKeys.some(k=>usedMarkers.has(k)))error('clock_marker_reused',{checkpoint:anchor.checkpoint});
    markerKeys.forEach(k=>usedMarkers.add(k));
    const pid=anchor.before.pid,ch=capture.channels.find(c=>c.pid===pid),a=matching(capture.events,anchor.before),b=matching(capture.events,anchor.after);
    if(typeof anchor.value!=='string'||!/^\d+$/.test(anchor.value)||typeof anchor.checkpoint!=='string')throw Error('Anchor value must be an integer string; checkpoint must name the comparable phase');
    if(a.length!==1||b.length!==1||b[0].cycle<a[0].cycle){error('clock_marker_missing_duplicate_or_reversed',{pid,checkpoint:anchor.checkpoint});continue;}
    const relative=BigInt(anchor.value)-BigInt(ch.start_counter),ns=Number(relative);
    if(relative<0n||!Number.isSafeInteger(ns)){error('clock_value_outside_capture',{pid});continue;}
    const beforeNs=a[0].cycle/capture.freq_mhz*1000,afterNs=b[0].cycle/capture.freq_mhz*1000;
    const row={pid,checkpoint:anchor.checkpoint,relative_sys_ns:ns,before_residual_ns:ns-beforeNs,after_residual_ns:ns-afterNs};rows.push(row);
    if(Math.max(Math.abs(row.before_residual_ns),Math.abs(row.after_residual_ns))>policy.max_absolute_residual_ns)error('clock_absolute_disagreement',row);
    if(!groups.has(anchor.checkpoint))groups.set(anchor.checkpoint,new Map());
    const group=groups.get(anchor.checkpoint);
    if(group.has(pid))error('duplicate_clock_checkpoint',{pid,checkpoint:anchor.checkpoint});
    group.set(pid,row);
  }
  // At least two independent checkpoints per core: one cannot detect elapsed-time loss.
  if(groups.size<2)error('clock_coverage_insufficient','At least two checkpoints across all selected cores are required');
  const spreads=[];
  for(const [checkpoint,group]of groups) {
    if(pids.some(pid=>!group.has(pid))){error('clock_core_missing',{checkpoint});continue;}
    const residuals=[...group.values()].map(r=>r.before_residual_ns),spread=Math.max(...residuals)-Math.min(...residuals);
    spreads.push({checkpoint,spread_ns:spread});
    if(spread>policy.max_cross_core_spread_ns)error('clock_cross_core_disagreement',{checkpoint,spread_ns:spread});
  }
  for(const pid of pids) {
    const local=rows.filter(r=>r.pid===pid);
    if(new Set(local.map(r=>r.relative_sys_ns)).size<2)error('clock_elapsed_coverage_missing',{pid});
  }
  return {rows,spreads,policy,errors,interpretation:'Independent clock residuals; no fitted offsets or reconstructed busy events.'};
}

function writeJson(file,value) {
  fs.mkdirSync(path.dirname(file),{recursive:true});
  const temp=file+`.${process.pid}.tmp`;fs.writeFileSync(temp,JSON.stringify(value,null,2)+'\n');fs.renameSync(temp,file);
}
export function main(args) {
  if(args.includes('--help')||!args.length) {
    console.log('node analyze-pipeline.mjs <one-report-dir> --config contract.json --out analysis.json [--log capture.log] [--clocks clocks.json] [--state state.json]\nnode analyze-pipeline.mjs bind-clocks <one-report-dir> --config contract.json --readback device-readback.json --out clocks.json\nState defaults to <contract>.state.json. Exit 0=qualified, 2=rejected/insufficient, 1=input error. No device execution.');return 0;
  }
  const bind=args[0]==='bind-clocks';if(bind)args=args.slice(1);
  const [directory,...rest]=args,options={};
  for(let i=0;i<rest.length;i+=2) {
    if(!['--config','--out',...(bind?['--readback']:['--clocks','--state','--log'])].includes(rest[i])||!rest[i+1]||options[rest[i]])throw Error('Invalid/duplicate CLI option');
    options[rest[i]]=path.resolve(rest[i+1]);
  }
  if(!options['--config']||!options['--out'])throw Error('--config and --out are required');
  const statePath=options['--state']||options['--config']+'.state.json';
  const inputs=[options['--config'],options['--clocks'],options['--readback'],options['--log']].filter(Boolean);
  if(inputs.includes(statePath)||inputs.includes(options['--out'])||statePath===options['--out'])throw Error('Output/state must not overwrite inputs or each other');
  const root=path.resolve(directory);
  for(const file of [statePath,options['--out']])if(file===root||file.startsWith(root+path.sep))throw Error('Keep output/state outside the raw report directory');
  try {
  const config=JSON.parse(fs.readFileSync(options['--config'])),history=fs.existsSync(statePath)?JSON.parse(fs.readFileSync(statePath)):null;
  const capture=readCapture(directory,config),clocks=options['--clocks']?JSON.parse(fs.readFileSync(options['--clocks'])):null;
  if(options['--log']) {
    const bytes=fs.readFileSync(options['--log']);capture.collection_log={sha256:digest(bytes)};
    capture.loss_reports=bytes.toString('utf8').split(/\r?\n/).filter(line=>/InstrProf\s+channel\b.*\bhas data loss\b/i.test(line));
  }
  if(bind) {
    if(!options['--readback'])throw Error('--readback is required');
    const bytes=fs.readFileSync(options['--readback']),readback=JSON.parse(bytes);
    if(readback.schema_version!==1||readback.case_id!==config.case_id||!Array.isArray(readback.anchors))throw Error('Readback requires schema_version, matching case_id and anchors');
    writeJson(options['--out'],{...readback,capture:capture.fingerprint,readback_sha256:digest(bytes),
      binding_note:'Hashes bind the submitted readback to this report for analysis; only subsequent independent clock checks can establish consistency with the captured execution.'});
    console.log('Clock evidence bound; run analysis to validate it.');return 0;
  }
  const result=analyzeCapture(capture,config,{clocks,history});
  result.contract_sha256=digest(fs.readFileSync(options['--config']));
  result.state_file=statePath;
  writeJson(statePath,result.state);writeJson(options['--out'],result);
  console.log(JSON.stringify({status:result.status,evidence_level:result.evidence_level,clock_required:result.clock_required,overlap:result.overlap,out:options['--out']}));
  return result.status==='qualified'?0:2;
  } catch(error) {
    // A failed rerun must not leave a previous accepted result at the requested output.
    writeJson(options['--out'],{schema_version:1,tool:'ascendc-pipeline-analysis',status:'error',overlap:null,error:error.message});
    throw error;
  }
}
if(process.argv[1]&&path.resolve(process.argv[1])===fileURLToPath(import.meta.url)) {
  try { process.exitCode=main(process.argv.slice(2)); }
  catch(error) { console.error(JSON.stringify({status:'error',overlap:null,error:error.message}));process.exitCode=1; }
}
