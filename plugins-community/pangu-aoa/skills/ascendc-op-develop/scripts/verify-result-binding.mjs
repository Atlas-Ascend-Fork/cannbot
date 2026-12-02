// -----------------------------------------------------------------------------------------------------------
// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.
// -----------------------------------------------------------------------------------------------------------

// Read-only check of generated result records against a measured implementation.
import fs from 'node:fs/promises';import path from 'node:path';import crypto from 'node:crypto';import {fileURLToPath} from 'node:url';
const sha=b=>crypto.createHash('sha256').update(b).digest('hex'),isHash=x=>typeof x==='string'&&/^[a-f0-9]{64}$/.test(x);
export async function verifyBindings(root,measurement,reports){
 root=path.resolve(root);const read=async f=>JSON.parse(await fs.readFile(path.resolve(root,f),'utf8')),m=await read(measurement),expected=m.build_artifact?.sha256,issues=[];
 if(!isHash(expected))issues.push('Measured library SHA256 missing');
 const sources={};for(const name of ['kernel.cpp','submission.py']){const h=sha(await fs.readFile(path.join(root,name)));sources[name]=h;if(m.sources?.[name]!==h)issues.push('Current runtime source differs from measured source: '+name);}
 const rows=[];for(const file of reports){const bytes=await fs.readFile(path.resolve(root,file)),p=JSON.parse(bytes),observed=p.libkernel_sha256??p.library_sha256??p.binding?.library_sha256??p.build_artifact?.sha256,errors=[];
 if(!isHash(observed)||observed!==expected)errors.push('Report library identity absent or differs from measured implementation');
 const checkedSources=[];
 for(const [key,name]of [['kernel_sha256','kernel.cpp'],['submission_sha256','submission.py']]){
  const values=[p[key],p.binding?.[key],p.sources?.[name],name==='submission.py'?p.arm_capture?.wrapper_sha256:undefined].filter(x=>x!==undefined);
  if(values.length)checkedSources.push(name);
  if(values.some(h=>h!==sources[name]))errors.push('Report source differs: '+name);
 }
 const cases=p.cases||p.results;if(!Array.isArray(cases)||!cases.length||cases.some(x=>x.passed!==true)||p.passed===false)errors.push('Not a complete passing generated result');
 rows.push({file,sha256:sha(bytes),observed_library_sha256:observed??null,checked_source_fields:checkedSources,source_identity_complete:checkedSources.length===2,passed_count:Array.isArray(cases)?cases.filter(x=>x.passed===true).length:null,total:Array.isArray(cases)?cases.length:null,binding_matches:errors.length===0,issues:errors});}
 return{schema_version:1,expected_library_sha256:expected??null,measurement,sources,rows,issues,passed:issues.length===0&&rows.length>0&&rows.every(x=>x.binding_matches),scope:'Generated-record consistency only. Does not prove actual dynamic loading, original-contract equivalence, timing/lease identity or full supported-domain correctness.'};
}
if(process.argv[1]&&path.resolve(process.argv[1])===fileURLToPath(import.meta.url)){try{const [measurement,...reports]=process.argv.slice(2);if(!measurement||!reports.length)throw Error('Usage: node skill/scripts/verify-result-binding.mjs result.json report1.json [report2.json...] (cwd=own source root)');const r=await verifyBindings(process.cwd(),measurement,reports);console.log(JSON.stringify(r,null,2));process.exitCode=r.passed?0:1;}catch(e){console.error(String(e.message));process.exitCode=2;}}
