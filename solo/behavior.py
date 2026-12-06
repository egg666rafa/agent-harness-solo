"""Narrow port of the archived FileDeliveryGate host-owned JSON CLI verifier."""
import json
import re
from pathlib import PurePosixPath

from .worker import safe_name


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def decode(text):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError('Duplicate fields')
        return result
    return json.loads(text, object_pairs_hook=unique)



def protected(path):
    parts = PurePosixPath(path.casefold()).parts
    leaf = parts[-1]
    return (any(p in {'test', 'tests', '__tests__', 'spec', 'specs', '.github', '.gitlab', 'fixtures'} for p in parts)
            or leaf in {'conftest.py', 'pytest.ini', 'tox.ini', 'setup.cfg', '.coveragerc'}
            or leaf.startswith('test_') or leaf.endswith(('_test.py', '.test.js', '.test.ts', '.spec.js', '.spec.ts')))


def freeze_behavior(value):
    if not isinstance(value, dict) or set(value) != {'entry', 'cases'}:
        raise ValueError('行为验收需要 entry 和 cases')
    entry, cases = value['entry'], value['cases']
    if not safe_name(entry) or not entry.endswith('.py') or protected(entry):
        raise ValueError('行为验收需要安全的 Python JSON CLI 入口')
    if not isinstance(cases, dict) or not 1 <= len(cases) <= 8:
        raise ValueError('需要 1–8 个可信验收用例')
    normalized = {}
    for ident, case in cases.items():
        if (not isinstance(ident,str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,63}', ident) or not isinstance(case, dict)
                or set(case) != {'input', 'expected'}):
            raise ValueError('验收用例需要合法 ID、input、expected')
        pair = {key: canonical(case[key]) for key in ('input', 'expected')}
        if any(len(text.encode('utf-8')) > 4000 for text in pair.values()):
            raise ValueError('行为验收输入或期望超过 4 KB')
        normalized[ident] = {key: decode(text) for key, text in pair.items()}
    return {'entry': entry, 'cases': dict(sorted(normalized.items()))}


def verify(behavior, files, fresh_box):
    rows = []
    for ident, case in behavior['cases'].items():
        status = 'missing_entry'
        if behavior['entry'] in files:
            with fresh_box(files) as box:
                rc, stdout, length = box.verify_json(behavior['entry'], canonical(case['input']).encode('utf-8'))
            status = 'nonzero_exit' if rc else 'invalid_output'
            if rc == 0 and length <= 8192:
                try:
                    actual = canonical(decode(stdout.decode('utf-8')))
                    status = 'pass' if actual == canonical(case['expected']) else 'wrong_result'
                except (ValueError, UnicodeError, RecursionError):
                    pass
        rows.append({'id': ident, 'status': status})
    return {'status': 'pass' if all(row['status'] == 'pass' for row in rows) else 'fail', 'cases': rows}
