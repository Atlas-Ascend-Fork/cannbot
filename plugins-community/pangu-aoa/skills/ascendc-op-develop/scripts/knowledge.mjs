// -----------------------------------------------------------------------------------------------------------
// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.
// -----------------------------------------------------------------------------------------------------------

// Dependency-free lookup confined to this skill's public Markdown knowledge.
import fs from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import {fileURLToPath} from 'node:url';
const here=fileURLToPath(import.meta.url);
const digest=text=>crypto.createHash('sha256').update(text).digest('hex');
const unquote=text=>text.trim().replace(/^(['"])(.*)\1$/,'$2');
const field=(meta,key)=>unquote(meta.match(new RegExp(`^${key}:\\s*(.*)$`,'m'))?.[1]||'');
const lower=text=>text.toLocaleLowerCase('en-US');
const within=(root,file)=>{const rel=path.relative(root,file);return rel===''||(!rel.startsWith('..')&&!path.isAbsolute(rel));};
const FILTERS=new Set(['kind','topic','language','chip','arch','cann','dtype','source_dtype','destination_dtype','source_memory','destination_memory','layout','stage']);
const stop=new Set(['a','an','the','to','from','in','on','of','for','and','or','with','how','use','using']);
const escape=text=>text.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
const has=(text,term)=>new RegExp(`(^|[^a-z0-9_])${escape(term)}($|[^a-z0-9_])`).test(lower(text));
const normalize=(key,value)=>{
 const text=lower(value.trim());
 if(key.includes('dtype'))return ({fp16:'float16',f16:'float16',fp32:'float32',f32:'float32',bf16:'bfloat16',fp64:'float64',f64:'float64'})[text]||text;
 if(key.endsWith('memory'))return ({vec:'ub',mat:'l1',acc:'l0c'})[text]||text;
 return text;
};
export function validateFilters(filters={}){
 if(!filters||typeof filters!=='object'||Array.isArray(filters))throw Error('Filters must be an object');
 for(const [key,value]of Object.entries(filters))if(!FILTERS.has(key)||typeof value!=='string'||!value.trim()||value.length>128)throw Error('Invalid knowledge filter: '+key);
 return Object.fromEntries(Object.entries(filters).map(([key,value])=>[key,normalize(key,value)]));
}
function facets(value={}){
 if(!value||typeof value!=='object'||Array.isArray(value))throw Error('Facets must be an object');
 return Object.fromEntries(Object.entries(value).map(([key,values])=>{
  if(key==='topic')throw Error('Declare document topics in topics, not scope facets');
  if(!Array.isArray(values)||!values.length)throw Error('Facets require nonempty arrays');
  return [key,[...new Set(values.map(value=>validateFilters({[key]:value})[key]))]];
 }));
}
function topics(meta){
 const raw=field(meta,'topics');if(!raw)return [];
 let values;try{values=JSON.parse(raw);}catch{throw Error('Topics must be a JSON array');}
 if(!Array.isArray(values)||!values.length||values.some(v=>typeof v!=='string'||v.length>128||!/^[a-z][a-z0-9-]*$/.test(v)))throw Error('Topics must be a nonempty JSON array of lowercase identifiers');
 return [...new Set(values)];
}
function mergedFacets(doc,section){
 if(section?.effective_facets)return section.effective_facets;
 const result={...doc.facets};
 for(const [key,values]of Object.entries(section?.facets||{})){
  if(result[key]&&values.some(v=>!result[key].includes(v)))throw Error('Section widens document facets: '+doc.id+'#'+section.id);
  result[key]=values;
 }
 return result;
}
function applicability(declared,filters){
 const matched={},unknown=[],conflicts={};
 for(const [key,value]of Object.entries(filters)){
  if(!declared[key])unknown.push(key);
  else if(declared[key].includes(value))matched[key]=value;
  else conflicts[key]={requested:value,declared:declared[key]};
 }
 return {status:Object.keys(conflicts).length?'conflict':unknown.length||!Object.keys(filters).length?'unknown':'conditional',matched_filters:matched,unknown_filters:unknown,conflicting_filters:conflicts,
  evidence_limit:'Declared routing scope only; original conditions and verification boundaries still apply.'};
}
function sourceField(meta,key){
 return meta.match(new RegExp(`^${key}:[^\\r\\n]*(?:\\r?\\n[ \\t]+[^\\r\\n]*)*`,'m'))?.[0]||'';
}
function sections(doc){
 const lines=doc.text.split(/\r?\n/),start=doc.text.slice(0,doc.text.length-doc.body.length).split(/\r?\n/).length-1;
 const found=[];let fence=null,pending=null;
 for(let i=start;i<lines.length;i++){
  const mark=lines[i].match(/^ {0,3}(`{3,}|~{3,})/);
  if(mark){if(!fence)fence=mark[1];else if(mark[1][0]===fence[0]&&mark[1].length>=fence.length)fence=null;continue;}
  if(fence)continue;
  const metadata=lines[i].match(/^<!-- knowledge-section: (.+) -->$/);
  if(metadata){
   if(pending)throw Error('Unattached knowledge section metadata: '+doc.path);
   const value=JSON.parse(metadata[1]);
   if(!value||typeof value!=='object'||Array.isArray(value)||Object.keys(value).some(k=>!['id','aliases','requires','facets'].includes(k))||!/^[a-z0-9][a-z0-9-]*$/.test(value.id||''))throw Error('Invalid knowledge section metadata: '+doc.path);
   for(const key of ['aliases','requires'])if(value[key]!==undefined&&(!Array.isArray(value[key])||value[key].some(x=>typeof x!=='string'||!x.trim())))throw Error('Invalid section '+key);
   pending={...value,facets:facets(value.facets),line:i+1};continue;
  }
  const heading=lines[i].match(/^## (.+)$/);
  if(heading){
   const id=pending?.id||lower(heading[1]).replace(/[^\p{L}\p{N}]+/gu,'-').replace(/^-|-$/g,'');
   if(found.length)found.at(-1).to_line=(pending?.line||i+1)-1;
   const aliasPhrases=pending?.aliases||[];
   found.push({id,title:heading[1],registered:!!pending,aliases:aliasPhrases.join(' '),aliasPhrases,requires:pending?.requires||[],facets:pending?.facets||{},metadata_line:pending?.line||null,from_line:i+1,to_line:lines.length});pending=null;
  }else if(pending&&lines[i].trim())throw Error('Section metadata must precede a level-2 heading: '+doc.path);
 }
 if(pending)throw Error('Unattached knowledge section metadata: '+doc.path);
 if(new Set(found.map(s=>s.id)).size!==found.length)throw Error('Duplicate section id: '+doc.path);
 for(const section of found){
  section.text=lines.slice(section.from_line-1,section.to_line).join('\n');
  mergedFacets(doc,section);
  for(const id of section.requires)if(!found.some(s=>s.id===id&&s.registered))throw Error('Unknown required section: '+id);
 }
 function visit(section,stack=new Set()){
  if(stack.has(section.id))throw Error('Cyclic required sections: '+doc.path);
  if(section.effective_facets)return;
  const declared=mergedFacets(doc,section);
  for(const id of section.requires){
   const required=found.find(s=>s.id===id);visit(required,new Set([...stack,section.id]));
   for(const [key,values]of Object.entries(required.effective_facets)){
    declared[key]=declared[key]?declared[key].filter(v=>values.includes(v)):values;
    if(!declared[key].length)throw Error('Incompatible required section facets: '+doc.id+'#'+section.id);
   }
  }
  section.effective_facets=declared;
 }
 for(const section of found)visit(section);
 doc.body_from_line=start+1;
 doc.intro_to_line=found.length?(found[0].metadata_line||found[0].from_line)-1:lines.length;
 return found;
}

export async function catalog(skillRoot,{proposedDocuments=[]}={}){
 const root=await fs.realpath(skillRoot),docs=[];
 const proposed=new Map(proposedDocuments.filter(d=>/^(knowledge|references)\//.test(d.path)).map(d=>[d.path,d.text]));
 function addDocument(relative,text){
  const front=text.match(/^---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|$)/);
  const meta=front?.[1]||'',body=text.slice(front?.[0].length||0);
  const doc={id:field(meta,'id')||relative.replace(/\.md$/,''),path:relative,title:body.match(/^#\s+(.+)$/m)?.[1]||relative,aliases:field(meta,'aliases'),scope:field(meta,'scope'),kind:field(meta,'kind')||'document',sources:sourceField(meta,'sources'),evidence:sourceField(meta,'evidence'),facets:facets(JSON.parse(field(meta,'facets')||'{}')),sha256:digest(text),text,body};
  doc.topics=topics(meta);doc.facets.kind=[doc.kind];doc.sections=sections(doc);docs.push(doc);
 }
 async function walk(dir){
  for(const entry of(await fs.readdir(dir,{withFileTypes:true})).sort((a,b)=>a.name.localeCompare(b.name))){
   const file=path.join(dir,entry.name);
   // Strategy definitions belong to the corpus reader; stale card folders cannot re-enable a second library.
   if(['strategy-corpus','strategy-corpus-releases','strategies'].some(name=>file===path.join(root,'references',name)))continue;
   if(file===path.join(root,'examples','cannbench_ops'))continue;
   if(entry.isSymbolicLink())throw Error('Knowledge symlinks are not supported');
   if(!entry.isDirectory()&&!entry.name.endsWith('.md'))continue;
   if(!within(root,await fs.realpath(file)))throw Error('Knowledge path escapes skill');
   if(entry.isDirectory())await walk(file);
   else if(entry.name.endsWith('.md')){
    const registeredPath=path.relative(root,file).split(path.sep).join('/');
    addDocument(registeredPath,proposed.get(registeredPath)??await fs.readFile(file,'utf8'));
    proposed.delete(registeredPath);
   }
  }
 }
 for(const name of ['knowledge','references','examples']){
  try{await walk(path.join(root,name));}catch(e){if(e.code!=='ENOENT')throw e;}
 }
 for(const [relative,text] of proposed){
  if(['strategy-corpus','strategy-corpus-releases','strategies'].some(name=>relative.startsWith('references/'+name+'/')))continue;
  addDocument(relative,text);
 }
 const ids=docs.map(d=>d.id);if(new Set(ids).size!==ids.length)throw Error('Duplicate knowledge id');
 return docs;
}

function terms(query){
 const text=lower(query),latin=[...new Set(text.match(/[a-z_][a-z0-9_:+.-]*/g)||[])].filter(t=>!stop.has(t));
 const chinese=[...new Set(text.match(/[\p{Script=Han}]{2,}/gu)||[])];
 // Numeric diagnostic codes are useful exact aliases, but arbitrary shape and
 // timing numbers in prose must not become symptom matches.
 const numeric=[...new Set(text.match(/\b\d{4,}\b/g)||[])];
 return {latin,chinese,numeric};
}
const prose=text=>text.replace(/^<!-- knowledge-section: .* -->\r?$/gm,'');
function score(doc,query){
 const q=terms(query),name=lower(doc.id+' '+doc.path),headline=lower(doc.title),aliases=lower(doc.aliases),body=lower(prose(doc.body));
 let value=0;
 for(const t of q.latin){
  const exact=new RegExp(`(^|[^a-z0-9_])${t.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')}($|[^a-z0-9_])`);
  value+=exact.test(aliases)?70:0;value+=exact.test(headline)?45:0;value+=exact.test(name)?35:0;value+=exact.test(body)?8:0;
 }
 for(const t of q.numeric)value+=has(aliases,t)?70:0;
 for(const t of q.chinese){
  value+=aliases.includes(t)?75:0;value+=headline.includes(t)?50:0;value+=body.includes(t)?15:0;
  const grams=[...new Set(Array.from(t).slice(0,-1).map((_,i)=>t.slice(i,i+2)))];
  if(grams.length)value+=grams.reduce((n,g)=>n+(aliases.includes(g)?8:0)+(headline.includes(g)?5:0)+(body.includes(g)?1:0),0)/grams.length;
 }
 return value;
}
function strength(doc,query){
 const q=terms(query),needle=lower(query.trim()),aliases=lower(doc.aliases),title=lower(doc.title);
 if(needle===lower(doc.id))return 'id';
 if(q.latin.some(t=>has(aliases,t))||q.numeric.some(t=>has(aliases,t))||q.chinese.some(t=>aliases.includes(t)))return 'alias';
 if(q.latin.some(t=>has(title,t))||q.chinese.some(t=>title.includes(t)))return 'heading';
 if(/^(?:[A-Za-z_]+::)*[A-Z][A-Za-z0-9_]*$/.test(query.trim())&&has(prose(doc.body),needle))return 'body_symbol';
 if((q.latin.length>1||q.chinese.length)&&lower(prose(doc.body)).includes(needle))return 'body_phrase';
 return 'weak_symptom_overlap';
}
function sectionHits(doc,query){
 if(lower(query.trim())===lower(doc.id))return [];
 const ranked=doc.sections.filter(s=>s.registered).map(section=>({section,value:score({id:section.id,path:'',title:section.title,aliases:section.aliases,body:section.text},query)}))
  .filter(row=>row.value>0).sort((a,b)=>b.value-a.value||a.section.from_line-b.section.from_line);
 return ranked;
}
function snippet(doc,query){
 const t=terms(query),pieces=[...t.latin,...t.chinese,...t.numeric],lines=doc.text.split(/\r?\n/);
 const start=doc.text.slice(0,doc.text.length-doc.body.length).split(/\r?\n/).length-1;
 let i=lines.findIndex((line,index)=>index>=start&&!line.startsWith('<!-- knowledge-section:')&&pieces.some(p=>lower(line).includes(p)));
 if(i<0){const grams=t.chinese.flatMap(t=>Array.from(t).slice(0,-1).map((_,i)=>t.slice(i,i+2)));i=lines.findIndex((line,index)=>index>=start&&grams.some(p=>line.includes(p)));}
 if(i<0)i=lines.findIndex(line=>line.startsWith('# '));
 i=Math.max(0,i);
 return {line:i+1,text:lines.slice(i,i+2).join('\n').slice(0,450),partial:true};
}
export async function searchKnowledge(skillRoot,query,{limit=3,filters={}}={}){
 if(typeof query!=='string'||!query.trim()||query.length>500)throw Error('Query must contain1..500 characters');
 if(!Number.isInteger(limit)||limit<1||limit>8)throw Error('Limit must be1..8');
 filters=validateFilters(filters);
 const strategyOnly=filters.kind==='strategy-card';
 const members=strategyOnly?(query.match(/\b[A-Za-z_]\w*(?:(?:\.|->|::)[A-Za-z_]\w*)+\b/g)||[]).map(value=>value.split(/\.|->|::/).at(-1)):[];
 const searchQuery=members.length?query+' '+members.join(' '):query;
 const docs=await catalog(skillRoot),matches=[],rejected=[];
 const needle=lower(query.trim());
 const separator=needle.indexOf('#');
 const exactDocument=separator<0?null:docs.find(doc=>lower(doc.id)===needle.slice(0,separator));
 const exactSection=exactDocument?.sections.find(section=>section.registered&&section.id===needle.slice(separator+1));
 for(const doc of exactSection?[exactDocument]:docs){
  if(strategyOnly&&doc.kind!=='strategy-card')continue;
  // Card discovery reads the applicability section and aliases before implementation examples.
  const gate=strategyOnly?doc.sections.find(s=>s.registered&&s.id==='when-to-use'):null;
  const searchDoc=strategyOnly?{...doc,body:[doc.scope,gate?.text].filter(Boolean).join('\n'),aliases:[doc.aliases,gate?.aliases].filter(Boolean).join(' ')}:doc;
  const candidates=exactSection?[{section:exactSection,value:1000}]:strategyOnly?[]:sectionHits(doc,query);
  const documentScore=exactSection?0:score(searchDoc,searchQuery);
  if(!documentScore&&!candidates.length)continue;
  let selected,state;
  for(const candidate of candidates.length?candidates:[{section:gate||null,value:0}]){
   // Topics describe the document, not prerequisite compatibility or device support.
   const declared={...mergedFacets(doc,candidate.section),...(doc.topics.length?{topic:doc.topics}:{})};
   const condition=applicability(declared,filters);
   if(condition.status==='conflict'){rejected.push({id:doc.id,section_id:candidate.section?.id||null,conflicts:condition.conflicting_filters});continue;}
   selected=candidate;state=condition;break;
  }
  if(!selected)continue;
  const section=selected.section;
  const value=documentScore+(selected?.value||0);
  if(!value)continue;
  let reason=exactSection?'id':strength(searchDoc,searchQuery);
  if(section){const local=strength({id:section.id,title:section.title,aliases:section.aliases,body:section.text},query);if(reason==='weak_symptom_overlap')reason=local;}
  const readId=section?doc.id+'#'+section.id:doc.id;
  matches.push({id:doc.id,read_id:readId,path:doc.path,title:doc.title,kind:doc.kind,topics:doc.topics,scope:doc.scope,sha256:doc.sha256,
   score:value,match_strength:reason,applicability:state,section_id:section?.id||null,
   ...(strategyOnly?{matched_symptom:gate?.aliasPhrases.find(phrase=>needle.includes(lower(phrase)))||null}:{}),
   ...(section?{line:section.from_line,text:section.text.slice(0,450),partial:true}:snippet(doc,query)),
   read:{id:readId,expectedSha256:doc.sha256}});
 }
 const strategyPriority=match=>match.match_strength==='id'?2:Number(Boolean(match.matched_symptom));
 matches.sort((a,b)=>(strategyOnly?strategyPriority(b)-strategyPriority(a):0)||Number(a.match_strength==='weak_symptom_overlap')-Number(b.match_strength==='weak_symptom_overlap')||b.score-a.score||a.path.localeCompare(b.path));
 return {query,filters,scope:strategyOnly?'Current frozen strategy-card applicability and aliases only':'Current frozen skill Markdown only; no task/trajectory/SDK search',matches:matches.slice(0,limit),rejected,
  not_found_meaning:'No lexical match does not establish that the capability or external documentation is absent'};
}
export async function readKnowledge(skillRoot,id,{from,lines=120,maxBytes=6000,expectedSha256}={}){
 const separator=id.indexOf('#'),documentId=separator<0?id:id.slice(0,separator),sectionId=separator<0?null:id.slice(separator+1);
 const doc=(await catalog(skillRoot)).find(d=>d.id===documentId||d.path===documentId||d.path===documentId+'.md');if(!doc)throw Error('Unknown knowledge id/path');
 const section=sectionId===null?null:doc.sections.find(s=>s.id===sectionId&&s.registered);if(sectionId!==null&&!section)throw Error('Unknown knowledge section');
 from??=section?.from_line||1;
 if(!Number.isInteger(from)||from<1||!Number.isInteger(lines)||lines<1||lines>400||!Number.isInteger(maxBytes)||maxBytes<1024||maxBytes>24000)throw Error('Invalid page limits');
 if(expectedSha256&&expectedSha256!==doc.sha256)throw Error('Knowledge changed; search again before continuing');
 const all=doc.text.split(/\r?\n/),endLine=section?.to_line||all.length;
 if(from>endLine||section&&from<section.from_line)throw Error('Page starts outside selected document/section');
 const context=[];
 if(section){
  const add=(start,end,role)=>{if(end>=start)context.push({role,from_line:start,to_line:end,text:all.slice(start-1,end).join('\n')});};
  add(doc.body_from_line,doc.intro_to_line,'document_introduction');
  const seen=new Set([section.id]);
  function required(current){for(const id of current.requires){if(seen.has(id))continue;seen.add(id);const parent=doc.sections.find(s=>s.id===id);required(parent);add(parent.from_line,parent.to_line,'required_section');}}
  required(section);
 }
 const selected=[];let size=context.reduce((n,c)=>n+Buffer.byteLength(c.text+'\n'),0);
 if(size>=maxBytes)throw Error('Required context exceeds byte budget; raise --bytes or read the full document');
 for(let i=from-1;i<Math.min(endLine,from-1+lines);i++){
  const bytes=Buffer.byteLength(all[i]+'\n');if(size+bytes>maxBytes)break;selected.push(all[i]);size+=bytes;
 }
 if(!selected.length)throw Error('Single line exceeds byte budget; raise --bytes');
 const end=from+selected.length-1,partial=end<endLine;
 return {id:doc.id,read_id:section?doc.id+'#'+section.id:doc.id,path:doc.path,title:doc.title,kind:doc.kind,topics:doc.topics,scope:doc.scope,facets:mergedFacets(doc,section),sources:doc.sources,evidence:doc.evidence,sha256:doc.sha256,
  read_scope:section?'section_with_context':'document',section_id:section?.id||null,section_end_line:section?.to_line||null,
  context,from_line:from,to_line:end,total_lines:all.length,content_bytes:size,partial,next_from_line:partial?end+1:null,text:selected.join('\n')};
}

async function main(){
 const [command,...argv]=process.argv.slice(2),root=path.resolve(path.dirname(here),'..');
 if(command==='search'){
  const words=[],options={};
  for(let i=0;i<argv.length;i++){
   if(argv[i]==='--limit')options.limit=Number(argv[++i]);
   else if(argv[i]==='--filters')options.filters=JSON.parse(argv[++i]);
   else if(argv[i].startsWith('--'))throw Error('Unknown search option: '+argv[i]);
   else words.push(argv[i]);
  }
  console.log(JSON.stringify(await searchKnowledge(root,words.join(' '),options),null,2));
 }else if(command==='read'){
  const id=argv.shift(),option=name=>{const i=argv.indexOf(name);return i<0?undefined:argv[i+1];};
  const options={};for(const [flag,key]of [['--from','from'],['--lines','lines'],['--bytes','maxBytes']])if(option(flag)!==undefined)options[key]=Number(option(flag));
  if(option('--sha'))options.expectedSha256=option('--sha');
  console.log(JSON.stringify(await readKnowledge(root,id,options),null,2));
 }else if(command==='list'){
  console.log(JSON.stringify((await catalog(root)).map(({id,path,title,kind,topics,scope,facets,sha256,sections})=>({id,path,title,kind,topics,scope,facets,sha256,sections:sections.filter(s=>s.registered).map(({id,title})=>({id,title}))})),null,2));
 }else throw Error('Use: node skill/scripts/knowledge.mjs search "API/error/symptom" [--limit 3 --filters JSON]; read <id[#section]> [--from N --lines N --bytes N --sha SHA]; list');
}
if(process.argv[1]&&path.resolve(process.argv[1])===here)main().catch(e=>{process.stderr.write(e.message+'\n');process.exitCode=1;});
