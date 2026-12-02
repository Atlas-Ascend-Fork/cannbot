// -----------------------------------------------------------------------------------------------------------
// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.
// -----------------------------------------------------------------------------------------------------------

import fs from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import {fileURLToPath, pathToFileURL} from 'node:url';
import {parseArgs} from 'node:util';
import * as knowledge from './knowledge.mjs';

const digest = value => crypto.createHash('sha256').update(value).digest('hex');
const hexDigest = /^[a-f0-9]{64}$/;
const string = {type: 'string'};
const boolean = {type: 'boolean'};
const readJson = async file => JSON.parse((await fs.readFile(file, 'utf8')).replace(/^\uFEFF/, ''));
const within = (base, target) => {
  const rel = path.relative(base, target);
  return rel !== '' && !rel.startsWith('..' + path.sep) && rel !== '..' && !path.isAbsolute(rel);
};

export async function queryKnowledge(skillRoot, {action = 'search', query, id, limit, filters, from, lines, bytes, sha256} = {}, api = knowledge) {
  if (action === 'search') return api.searchKnowledge(skillRoot, query, {limit, filters});
  if (action === 'read') {
    if (typeof id !== 'string' || !id.trim()) throw Error('Provide a knowledge read_id');
    return api.readKnowledge(skillRoot, id, {from, lines, maxBytes: bytes, expectedSha256: sha256});
  }
  if (action === 'list') return {
    documents: (await api.catalog(skillRoot)).map(({id, path: docPath, title, kind, topics, scope, facets, sha256: docSha, sections}) => ({
      id, path: docPath, title, kind, topics, scope, facets, sha256: docSha,
      sections: sections.filter(s => s.registered).map(({id: sectionId, title: sectionTitle}) => ({id: sectionId, title: sectionTitle})),
    })),
  };
  throw Error('Unknown query action: ' + action);
}

export const publicUsage = `query TEXT [--limit N] [--filters JSON]
query read READ_ID [--from N] [--lines N] [--bytes N] [--sha SHA]
query list`;

export const examplesUsage = `query examples|code TEXT [--operator ID] [--path DIR] [--limit N]
query examples|code read PATH [--from N] [--lines N] [--bytes N] [--sha SHA]`;

export const fullUsage = [publicUsage, examplesUsage].join('\n\n');

const SKIP_DIRS = new Set(['build', 'dist', '__pycache__', 'node_modules', 'artifacts']);
const CODE_FILE = /\.(?:c|cc|cpp|cxx|h|hpp|hxx|asc|inc|py|md|cmake)$/i;
const STOP_WORDS = new Set(['the', 'and', 'for', 'with', 'from', 'this', 'that', 'are', 'can', 'not', 'has', 'was', 'into', 'after', 'before', 'but', 'its', 'void', 'int', 'const', 'return', 'include']);

function lexicalTokens(text) {
  const out = [];
  for (const token of String(text ?? '').match(/[A-Za-z0-9_]+|[\u3400-\u9fff]+/g) || []) {
    if (/^[\u3400-\u9fff]/.test(token)) {
      if (token.length === 1) out.push(token);
      else for (let i = 0; i < token.length - 1; i++) out.push(token.slice(i, i + 2));
    } else {
      const low = token.toLowerCase();
      if (!STOP_WORDS.has(low)) out.push(low);
      const pieces = token.replace(/([a-z0-9])([A-Z])/g, '$1_$2').toLowerCase().split('_').filter(p => p.length > 1 && !STOP_WORDS.has(p));
      if (pieces.length > 1) out.push(...pieces);
    }
  }
  return out;
}

async function collectExampleFiles(skillRoot, {operator, pathFilter} = {}) {
  const examplesRoot = await fs.realpath(path.join(skillRoot, 'examples'));
  const files = [];
  const normalizedFilter = pathFilter ? pathFilter.replace(/\\/g, '/').replace(/^examples\/+/, '').replace(/^\/+|\/+$/g, '') : null;
  async function walk(dir) {
    let entries;
    try {
      entries = await fs.readdir(dir, {withFileTypes: true});
    } catch {
      return;
    }
    for (const entry of entries.sort((a, b) => a.name.localeCompare(b.name))) {
      if (entry.name.startsWith('.') || SKIP_DIRS.has(entry.name) || /^PROF_/i.test(entry.name) || entry.isSymbolicLink()) continue;
      const full = path.join(dir, entry.name);
      const relFromExamples = path.relative(examplesRoot, full).split(path.sep).join('/');
      if (operator) {
        const parts = relFromExamples.split('/');
        const opName = parts[0] === 'cannbench_ops' ? parts[1] : parts[0];
        if (opName && opName !== operator) continue;
      }
      if (normalizedFilter && !relFromExamples.startsWith(normalizedFilter) && !normalizedFilter.startsWith(relFromExamples)) continue;
      if (entry.isDirectory()) {
        await walk(full);
      } else if (entry.isFile() && (CODE_FILE.test(entry.name) || entry.name === 'CMakeLists.txt')) {
        if (normalizedFilter && relFromExamples !== normalizedFilter && !relFromExamples.startsWith(normalizedFilter + '/')) continue;
        let stat;
        try { stat = await fs.stat(full); } catch { continue; }
        if (stat.size > 1024 * 1024) continue;
        const raw = await fs.readFile(full);
        if (raw.includes(0)) continue;
        const text = raw.toString('utf8').replace(/\r\n/g, '\n');
        const parts = relFromExamples.split('/');
        const op = parts[0] === 'cannbench_ops' ? parts[1] || null : parts[0] || null;
        files.push({
          path: 'examples/' + relFromExamples,
          operator: op,
          sha256: digest(raw),
          text,
        });
      }
    }
  }
  await walk(examplesRoot);
  return files;
}

export async function searchExamples(skillRoot, query, {operator, path: pathFilter, limit = 5} = {}) {
  if (typeof query !== 'string' || !query.trim() || query.length > 500) throw Error('Query must contain 1..500 characters');
  if (!Number.isInteger(limit) || limit < 1 || limit > 8) throw Error('Limit must be 1..8');
  const docs = await collectExampleFiles(skillRoot, {operator, pathFilter});
  const qTokens = [...new Set(lexicalTokens(query))];
  if (!docs.length || !qTokens.length) return {query, operator: operator || null, path: pathFilter || null, method: 'bm25', matches: []};
  const wanted = new Set(qTokens);
  const df = new Map(qTokens.map(t => [t, 0]));
  const indexed = docs.map(doc => {
    const tokens = lexicalTokens(doc.path + '\n' + doc.text);
    const freq = new Map();
    for (const t of tokens) if (wanted.has(t)) freq.set(t, (freq.get(t) || 0) + 1);
    for (const t of freq.keys()) df.set(t, df.get(t) + 1);
    return {doc, length: tokens.length, freq};
  });
  const avgLen = indexed.reduce((s, d) => s + d.length, 0) / (indexed.length || 1);
  const k1 = 1.2, b = 0.75;
  const scored = [];
  for (const {doc, length, freq} of indexed) {
    if (!freq.size) continue;
    let score = 0;
    for (const t of qTokens) {
      const tf = freq.get(t) || 0;
      if (!tf) continue;
      const docFreq = df.get(t) || 0;
      const idf = Math.log(1 + (indexed.length - docFreq + 0.5) / (docFreq + 0.5));
      score += idf * (tf * (k1 + 1)) / (tf + k1 * (1 - b + b * length / (avgLen || 1)));
    }
    if (/\/(?:op_kernel|csrc)\//i.test(doc.path) || /kernel\.(?:cpp|asc|py)$/i.test(doc.path)) score *= 1.15;
    const lines = doc.text.split('\n');
    let bestLine = 1, bestHits = -1;
    for (let i = 0; i < lines.length; i++) {
      const low = lines[i].toLowerCase();
      let hits = 0;
      for (const t of qTokens) if (low.includes(t)) hits++;
      if (hits > bestHits) { bestHits = hits; bestLine = i + 1; }
    }
    const start = Math.max(1, bestLine - 1), end = Math.min(lines.length, start + 5);
    scored.push({
      path: doc.path,
      operator: doc.operator,
      sha256: doc.sha256,
      score: Number(score.toFixed(4)),
      line: bestLine,
      snippet: lines.slice(start - 1, end).join('\n').slice(0, 600),
      read: {path: doc.path, from: start, sha256: doc.sha256},
    });
  }
  scored.sort((a, b) => b.score - a.score || a.path.localeCompare(b.path));
  return {
    query,
    operator: operator || null,
    path: pathFilter || null,
    method: 'bm25',
    total_matches: scored.length,
    matches: scored.slice(0, limit),
  };
}

export async function readExample(skillRoot, targetPath, {from = 1, lines = 80, bytes = 6000, sha256} = {}) {
  if (typeof targetPath !== 'string' || !targetPath.trim()) throw Error('Provide an example file path');
  if (!Number.isInteger(from) || from < 1 || !Number.isInteger(lines) || lines < 1 || lines > 400 || !Number.isInteger(bytes) || bytes < 256 || bytes > 24000)
    throw Error('Invalid page limits');
  if (sha256 !== undefined && !hexDigest.test(sha256)) throw Error('Expected a SHA-256 digest for --sha');
  const examplesRoot = await fs.realpath(path.join(skillRoot, 'examples'));
  const normalized = targetPath.replace(/\\/g, '/').replace(/^\/+/, '');
  const relative = normalized.startsWith('examples/') ? normalized.slice('examples/'.length) : normalized;
  const candidate = path.resolve(examplesRoot, relative);
  const real = await fs.realpath(candidate);
  if (!within(examplesRoot, real) || (await fs.lstat(candidate)).isSymbolicLink() || !(await fs.stat(real)).isFile())
    throw Error('Example path must be a regular file inside skill/examples');
  const raw = await fs.readFile(real);
  if (raw.includes(0)) throw Error('Binary example file cannot be read as text');
  const actualSha = digest(raw);
  if (sha256 && actualSha !== sha256) throw Error('Example file SHA changed; search again');
  const all = raw.toString('utf8').replace(/\r\n/g, '\n').split('\n');
  if (from > all.length) throw Error('Start line is outside the file');
  const selected = [];
  let size = 0;
  for (let i = from - 1; i < Math.min(all.length, from - 1 + lines); i++) {
    const lineBytes = Buffer.byteLength(all[i] + '\n');
    if (size + lineBytes > bytes) break;
    selected.push(all[i]);
    size += lineBytes;
  }
  if (!selected.length) throw Error('Single line exceeds byte budget; raise --bytes');
  const toLine = from + selected.length - 1;
  const partial = toLine < all.length;
  return {
    path: 'examples/' + path.relative(examplesRoot, real).split(path.sep).join('/'),
    sha256: actualSha,
    from_line: from,
    to_line: toLine,
    total_lines: all.length,
    content_bytes: size,
    partial,
    next_from_line: partial ? toLine + 1 : null,
    text: selected.join('\n'),
  };
}

export async function runExamplesQuery(skillRoot, args) {
  if (!args.length || args[0] === '--help') return examplesUsage;
  if (args[0] === 'read') {
    const {values: v, positionals} = parseArgs({
      args: args.slice(1),
      allowPositionals: true,
      options: {from: string, lines: string, bytes: string, sha: string, sha256: string},
    });
    if (positionals.length !== 1) throw Error('Provide one example file path');
    const numeric = Object.fromEntries(['from', 'lines', 'bytes'].filter(key => v[key] !== undefined).map(key => [key, Number(v[key])]));
    return readExample(skillRoot, positionals[0], {...numeric, sha256: v.sha ?? v.sha256});
  }
  const {values: v, positionals} = parseArgs({
    args,
    allowPositionals: true,
    options: {operator: string, path: string, limit: string},
  });
  return searchExamples(skillRoot, positionals.join(' '), {
    operator: v.operator,
    path: v.path,
    limit: v.limit === undefined ? undefined : Number(v.limit),
  });
}

export async function runPublicQuery(skillRoot, args) {
  if (!args.length || args[0] === '--help') return publicUsage;
  if (['repo', 'teacher', 'source'].includes(args[0]))
    throw Error('Repository source retrieval is not bundled in this plugin; use a task-provided external source checkout.');
  if (args[0] === 'examples' || args[0] === 'code') return runExamplesQuery(skillRoot, args.slice(1));
  if (args[0] === 'read') {
    const {values, positionals} = parseArgs({args: args.slice(1), allowPositionals: true, options: {from: string, lines: string, bytes: string, sha: string}});
    if (positionals.length !== 1) throw Error('Provide one knowledge read_id');
    if (values.sha !== undefined && !hexDigest.test(values.sha)) throw Error('Expected a SHA-256 digest for --sha');
    const numeric = Object.fromEntries(['from', 'lines', 'bytes'].filter(key => values[key] !== undefined).map(key => [key, Number(values[key])]));
    return queryKnowledge(skillRoot, {action: 'read', id: positionals[0], sha256: values.sha, ...numeric});
  }
  if (args[0] === 'list' && args.length === 1) return queryKnowledge(skillRoot, {action: 'list'});
  const {values, positionals} = parseArgs({args, allowPositionals: true, options: {limit: string, filters: string}});
  return queryKnowledge(skillRoot, {
    query: positionals.join(' '),
    limit: values.limit === undefined ? undefined : Number(values.limit),
    filters: values.filters === undefined ? undefined : JSON.parse(values.filters),
  });
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    const args = process.argv.slice(2);
    const result = await runPublicQuery(path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..'), args);
    const output = typeof result === 'string'
      ? (args.length && ['examples', 'code'].includes(args[0]) ? result : fullUsage)
      : JSON.stringify(result, null, 2);
    console.log(output);
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
