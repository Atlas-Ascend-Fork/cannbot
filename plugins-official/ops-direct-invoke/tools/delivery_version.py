#!/usr/bin/env python3
# ----------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------
"""Capture or check delivery identities; never run tests or decide acceptance."""
import argparse
import hashlib
import json
import logging
from pathlib import Path
import sys

LOGGER = logging.getLogger(__name__)

IGNORED = {'.git', '__pycache__', '.pytest_cache', 'case-cache', '.case_cache', 'testcase_output'}
PATH_FIELDS = ('source_root', 'test_root', 'import_root', 'results_root')
TEXT_FIELDS = ('module', 'entry', 'device', 'status', 'limitations')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inventory(root):
    if root.is_symlink():
        raise ValueError(f'delivery does not follow symlinks: {root}')
    files = {}
    for path in sorted(root.rglob('*')):
        if any(part in IGNORED for part in path.relative_to(root).parts):
            continue
        if path.is_symlink():
            raise ValueError(f'delivery does not follow symlinks: {path}')
        if path.is_file():
            files[path.relative_to(root).as_posix()] = digest(path)
    if not files:
        raise ValueError(f'empty delivery asset tree: {root}')
    return files


def capture(data):
    if not isinstance(data, dict):
        raise ValueError('delivery input must be a mapping')
    for key in PATH_FIELDS:
        value = data.get(key)
        if not isinstance(value, str) or not Path(value).is_absolute() or not Path(value).is_dir():
            raise ValueError(f'{key} must be an existing absolute directory')
    for key in TEXT_FIELDS:
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ValueError(f'{key} must be nonempty text')
    if data['status'] not in {'validated', 'baseline_fallback'}:
        raise ValueError('status must be validated or baseline_fallback')
    result = {key: data[key] for key in (*PATH_FIELDS, *TEXT_FIELDS)}
    result['schema_version'] = 1
    for key in ('inputs', 'evidence'):
        values = data.get(key)
        if not isinstance(values, list) or not values or any(not isinstance(p, str) for p in values):
            raise ValueError(f'{key} must list existing absolute files')
        result[key] = {}
        for name in values:
            path = Path(name)
            if not path.is_absolute() or path.is_symlink():
                raise ValueError(f'invalid {key} file: {name}')
            if not path.is_file() or not path.stat().st_size:
                raise ValueError(f'invalid {key} file: {name}')
            result[key][name] = digest(path)
    result['source_files'] = inventory(Path(data['source_root']))
    result['test_files'] = inventory(Path(data['test_root']))
    return result


def check(data):
    if not isinstance(data, dict) or data.get('schema_version') != 1:
        raise ValueError('unsupported delivery manifest')
    original = dict(data)
    for key in ('inputs', 'evidence'):
        if not isinstance(data.get(key), dict):
            raise ValueError(f'missing {key} hashes')
        original[key] = list(data[key])
    if capture(original) != data:
        raise ValueError('delivery identity changed; produce current validation evidence')
    return data


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument('--input', type=Path, help='description JSON for capture')
    choice.add_argument('--manifest', type=Path, help='check a frozen manifest')
    parser.add_argument('--output', type=Path, help='new manifest path; never overwritten')
    args = parser.parse_args()
    try:
        if args.input:
            if not args.output:
                raise ValueError('--input requires --output')
            result = capture(json.loads(args.input.read_text()))
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open('x') as stream:
                stream.write(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
        else:
            if args.output:
                raise ValueError('--output is only valid with --input')
            check(json.loads(args.manifest.read_text()))
        LOGGER.info('delivery identity: PASS (acceptance and test results require independent review)')
    except (OSError, ValueError, TypeError, KeyError) as error:
        parser.exit(1, f'delivery identity: {error}\n')


if __name__ == '__main__':
    main()
