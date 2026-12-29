from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
import traceback
import uuid
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlparse

VERSION = 'v1'
ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / 'verifier' / 'runs'
CRITERIA = json.loads((ROOT / 'verifier' / VERSION / 'criteria.json').read_text(encoding='utf-8'))
EXPECTED = CRITERIA['expected']
ROSTER = Path('/mnt/agents/work/sleepless-flower-under-sealevel')
START_WALL = time.monotonic()
STARTED = datetime.now(timezone(timedelta(hours=8)))
checks = []


def now():
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec='milliseconds')


def sha256(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git_blob(path: Path):
    return subprocess.run(['git', '-C', str(ROOT), 'hash-object', str(path)], check=True, capture_output=True, text=True).stdout.strip()


def check(name, condition, actual=None):
    checks.append({'name': name, 'passed': bool(condition), 'actual': actual})


def atomic_write(path: Path, content: str):
    temp = path.with_name(f'.{path.name}.{uuid.uuid4().hex}.tmp')
    try:
        temp.write_text(content, encoding='utf-8')
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def execute():
    required = ['README.md', 'ledger/device-institute-index.md', 'ledger/confusion-register.md']
    for rel in required:
        check(f'exists:{rel}', (ROOT / rel).is_file())
    index = (ROOT / 'ledger/device-institute-index.md').read_text(encoding='utf-8')
    confusion = (ROOT / 'ledger/confusion-register.md').read_text(encoding='utf-8')
    readme = (ROOT / 'README.md').read_text(encoding='utf-8')

    for rel, expected in EXPECTED['sha256'].items():
        actual = sha256(ROOT / rel)
        check(f'iteration_sha256:{rel}', actual == expected, actual)

    rows = [line for line in index.splitlines() if line.startswith('| D-')]
    ids = [line.split('|')[1].strip() for line in rows]
    check('master_row_count', len(rows) == EXPECTED['master_records'], len(rows))
    check('master_ids_sequential', ids == [f'D-{i:03d}' for i in range(1, 21)], ids)
    check('source_section_count', len(re.findall(r'^### S\d{2} · ', index, flags=re.M)) == EXPECTED['source_sections'])
    source_ids = re.findall(r'^### (S\d{2}) · ', index, flags=re.M)
    check('source_ids_sequential', source_ids == [f'S{i:02d}' for i in range(1, 35)], source_ids)
    source_urls = re.findall(r'^- URL：(https?://\S+)$', index, flags=re.M)
    check('source_url_count_unique', len(source_urls) == 34 and len(set(source_urls)) == 34, len(source_urls))
    check('retrieval_date_present', '证据清单（检索日期均为2026-12-29）' in index)

    status_literals = {
        'operating': '| `operating` | 已建成并有运行证据 | 11 |',
        'under_construction': '| `under_construction` | 在建 | 3 |',
        'installation_commissioning': '| `installation_commissioning` | 安装调试 | 2 |',
        'integrated_trial': '| `integrated_trial` | 集成调试／试运行 | 1 |',
        'design_planned': '| `design_planned` | 规划研制或设计 | 3 |',
    }
    for status, literal in status_literals.items():
        check(f'status_definition:{status}', literal in index)
    check('status_sum_20', sum(EXPECTED['status_counts'].values()) == 20)
    check('master_support_facility_two', sum('`support_facility`' in row for row in rows) == 2)
    check('craft_non_tokamak', any(row.startswith('| D-016') and '非托卡马克' in row and '集成调试／试运行' in row for row in rows))
    check('cfqs_split', any(row.startswith('| D-005') and '已建成／有运行证据' in row for row in rows) and any(row.startswith('| D-012') and '安装调试' in row for row in rows))
    check('best_roles_and_target', any(row.startswith('| D-011') and '项目主导' in row and '技术承担' in row and '预计2027年建成' in row for row in rows))
    check('hh170_planning_q2', any(row.startswith('| D-018') and '正在规划研制' in row and '目标等效Q＞2' in row for row in rows))
    check('sunist2_single_cooperative_row', sum(row.startswith('| D-007') for row in rows) == 1 and any(row.startswith('| D-007') and '合作建设运行' in row for row in rows))
    check('ntst_ctrfr_no_fusion_boundary', '相应实验不发生聚变反应' in index and '不得凭项目名称推定实际聚变反应或中子产生' in index)

    for literal in EXPECTED['required_index_literals']:
        check(f'required_literal:{literal}', literal in index)
    check('readme_device_directory', 'device-institute-index.md' in readme and '首版20项，非穷尽' in readme)
    check('readme_device_queue', '| 聚变装置—机构总索引 |' in readme)
    check('readme_confusion_range', 'C-001~013' in readme and 'E-001→E-003' in readme)
    for i in range(1, 14):
        check(f'confusion_C_{i:03d}_once', confusion.count(f'## C-{i:03d} ') == 1)
    for i in range(1, 4):
        check(f'confusion_E_{i:03d}_present', f'E-{i:03d}（2026-12-' in confusion)
    check('e003_limited_not_reversed', '本勘误只纠正地域泛化，**不推翻**C-001关于星火一号项目时间线的核心结论' in confusion)

    for rel, expected in EXPECTED['old_git_blobs'].items():
        actual = git_blob(ROOT / rel)
        check(f'old_blob:{rel}', actual == expected, actual)
    for rel, expected in EXPECTED['roster_sha256'].items():
        actual = sha256(ROSTER / rel)
        check(f'roster_baseline:{rel}', actual == expected, actual)

    relative_links = re.findall(r'\]\(([^)]+)\)', index)
    local_links = [x for x in relative_links if not urlparse(x).scheme]
    check('internal_links_exist', all((ROOT / 'ledger' / link).is_file() for link in local_links), local_links)
    check('spark_is_link_not_duplicate', index.count('](spark-one-xinghuo.md)') == 1 and not any('星火一号' in row.split('|')[2] for row in rows))
    check('cfedr_pending_not_master', 'CFEDR／CFETR：规划／待核，不列入20项主表' in index and not any('CFEDR' in row or 'CFETR' in row for row in rows))

    addition = confusion.split('## 装置索引防串位追加', 1)[-1]
    corpus = index + '\n' + addition
    hits = [x for x in EXPECTED['forbidden_privacy_labels'] if x in corpus]
    check('privacy_labels_absent', not hits, hits)
    check('privacy_email_absent', not re.findall(r'(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b', corpus))
    check('privacy_mobile_absent', not re.findall(r'(?<!\d)1[3-9]\d{9}(?!\d)', corpus))
    raw_files = [str(p.relative_to(ROOT)) for p in ROOT.rglob('*') if p.is_file() and '.git' not in p.parts and p.suffix.lower() in {'.pdf', '.html', '.htm', '.headers', '.cookies'}]
    check('no_raw_source_files_archived', not raw_files, raw_files)
    return {
        'master_records': len(rows),
        'source_sections': len(source_ids),
        'support_facilities': sum('`support_facility`' in row for row in rows),
        'old_blobs_checked': len(EXPECTED['old_git_blobs']),
        'roster_files_checked': len(EXPECTED['roster_sha256']),
    }


def persist(result):
    RUNS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone(timedelta(hours=8))).strftime('%Y%m%dT%H%M%S%z')
    path = RUNS / f'{stamp}_{VERSION}_{result["status"].lower()}_{uuid.uuid4().hex[:8]}.json'
    result['run_file'] = str(path.relative_to(ROOT))
    atomic_write(path, json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    index_entry = {k: result[k] for k in ['timestamp', 'version', 'status', 'exit_code', 'command', 'duration_ms', 'checks_total', 'checks_passed', 'checks_failed', 'run_file']}
    with (RUNS / 'index.jsonl').open('a', encoding='utf-8') as f:
        f.write(json.dumps(index_entry, ensure_ascii=False) + '\n')
    return path


exit_code = 2
try:
    values = execute()
    failed = [c for c in checks if not c['passed']]
    exit_code = 1 if failed else 0
    result = {
        'schema': 'fusion-device-verifier-run/v1',
        'timestamp': now(),
        'started_at': STARTED.isoformat(timespec='milliseconds'),
        'version': VERSION,
        'iteration_commit': CRITERIA['iteration_commit'],
        'command': ' '.join(shlex.quote(x) for x in sys.orig_argv),
        'exit_code': exit_code,
        'duration_ms': round((time.monotonic() - START_WALL) * 1000, 3),
        'status': 'FAIL' if failed else 'PASS',
        'checks_total': len(checks),
        'checks_passed': len(checks) - len(failed),
        'checks_failed': len(failed),
        'errors': failed,
        'values': values,
        'checks': checks,
    }
except Exception as exc:
    result = {
        'schema': 'fusion-device-verifier-run/v1',
        'timestamp': now(),
        'started_at': STARTED.isoformat(timespec='milliseconds'),
        'version': VERSION,
        'iteration_commit': CRITERIA['iteration_commit'],
        'command': ' '.join(shlex.quote(x) for x in sys.orig_argv),
        'exit_code': 2,
        'duration_ms': round((time.monotonic() - START_WALL) * 1000, 3),
        'status': 'ERROR',
        'checks_total': len(checks),
        'checks_passed': sum(c['passed'] for c in checks),
        'checks_failed': sum(not c['passed'] for c in checks),
        'errors': [{'name': 'uncaught_exception', 'passed': False, 'actual': f'{type(exc).__name__}: {exc}'}],
        'traceback': traceback.format_exc(),
        'checks': checks,
    }
path = persist(result)
print(json.dumps({'status': result['status'], 'version': VERSION, 'checks_total': result['checks_total'], 'checks_passed': result['checks_passed'], 'checks_failed': result['checks_failed'], 'exit_code': exit_code, 'run_file': result['run_file'], 'errors': result['errors']}, ensure_ascii=False, indent=2))
raise SystemExit(exit_code)
