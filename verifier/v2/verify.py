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

VERSION = 'v2'
ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / 'verifier' / 'runs'
CRITERIA_PATH = ROOT / 'verifier' / VERSION / 'criteria.json'
CRITERIA = json.loads(CRITERIA_PATH.read_text(encoding='utf-8'))
EXPECTED = CRITERIA['expected']
ROSTER = Path(CRITERIA['roster_root'])
START_WALL = time.monotonic()
STARTED = datetime.now(timezone(timedelta(hours=8)))
checks = []


def now():
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec='milliseconds')


def sha256(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git_blob(path: Path):
    return subprocess.run(
        ['git', '-C', str(ROOT), 'hash-object', str(path)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def git_show(path: str):
    return subprocess.run(
        ['git', '-C', str(ROOT), 'show', f'{CRITERIA["iteration_commit"]}:{path}'],
        check=True, capture_output=True, text=True, encoding='utf-8',
    ).stdout


def repository_head():
    return subprocess.run(
        ['git', '-C', str(ROOT), 'rev-parse', 'HEAD'],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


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
    verifier_index = (ROOT / 'verifier/README.md').read_text(encoding='utf-8')

    for rel, expected in EXPECTED['sha256'].items():
        actual = sha256(ROOT / rel)
        check(f'iteration_sha256:{rel}', actual == expected, actual)

    extract_spec = CRITERIA['evidence_extract']
    extract_path = Path(extract_spec['path'])
    check('evidence_extract_exists', extract_path.is_file())
    check('evidence_extract_sha256', sha256(extract_path) == extract_spec['sha256'], sha256(extract_path))
    extract = json.loads(extract_path.read_text(encoding='utf-8'))
    patch_spec = CRITERIA['count_patch_audit']
    patch_path = Path(patch_spec['path'])
    check('count_patch_audit_exists', patch_path.is_file())
    check('count_patch_audit_sha256', sha256(patch_path) == patch_spec['sha256'], sha256(patch_path))
    patch = json.loads(patch_path.read_text(encoding='utf-8'))
    check('count_patch_status', patch.get('status') == 'PATCHED_NOT_REBUILT', patch.get('status'))
    check('count_patch_old_literals_absent', patch.get('old_count_literals_absent') is True)
    check('count_patch_new_literals_once', patch.get('new_count_literals_present_once') is True)
    for rel, expected in EXPECTED['sha256'].items():
        actual = patch.get('candidate_sha256_after_patch', {}).get(rel)
        check(f'count_patch_binds_final:{rel}', actual == expected, actual)
    generator_path = Path(patch['generator']['path'])
    check('generator_backup_exists', Path(patch['generator']['backup']).is_file())
    check('generator_patched_sha256', sha256(generator_path) == patch['generator']['after_sha256'], sha256(generator_path))
    generator = generator_path.read_text(encoding='utf-8')
    for item in patch['replacements']:
        literal = f"index=index.replace('{item['old']}','{item['new']}',1)"
        check(f'generator_replacement:{item["old"]}', literal in generator)

    decision = extract['decision']
    record = extract['record']
    check('extract_base_commit', extract['base_head'] == CRITERIA['iteration_commit'], extract['base_head'])
    check('extract_decision_record', decision.get('record_id') == 'D-021' and record.get('record_id') == 'D-021')
    check('extract_decision_counts', {
        'master_records': decision.get('master_records_after'),
        'institution_subjects': decision.get('institution_subjects_after'),
        'source_sections': decision.get('sources_after'),
        'design_planned': decision.get('design_planned_after'),
    } == {
        'master_records': EXPECTED['master_records'],
        'institution_subjects': EXPECTED['institution_subjects'],
        'source_sections': EXPECTED['source_sections'],
        'design_planned': EXPECTED['status_counts']['design_planned'],
    })
    check('extract_pending_fields', extract.get('pending_fields') == ['项目法人', '正式立项批复', '实际开工状态'], extract.get('pending_fields'))
    check('extract_privacy_whitelist', extract.get('privacy') == {
        'selection_only': True,
        'raw_pdf_archived': False,
        'personal_or_contact_fields_retained': False,
    }, extract.get('privacy'))

    rows = [line for line in index.splitlines() if line.startswith('| D-')]
    ids = [line.split('|')[1].strip() for line in rows]
    check('master_row_count', len(rows) == EXPECTED['master_records'], len(rows))
    check('master_ids_sequential', ids == [f'D-{i:03d}' for i in range(1, EXPECTED['master_records'] + 1)], ids)
    check('institution_subject_count_literal', f'{EXPECTED["master_records"]}项装置／设施、{EXPECTED["institution_subjects"]}个机构主体' in index)

    source_pattern = re.compile(r'^### (S\d{2}) · ([^\n]+)\n\n(.*?)(?=^### S\d{2} · |\Z)', flags=re.M | re.S)
    source_matches = list(source_pattern.finditer(index))
    source_ids = [m.group(1) for m in source_matches]
    source_map = {m.group(1): {'publisher': m.group(2).strip(), 'body': m.group(3)} for m in source_matches}
    check('source_section_count', len(source_ids) == EXPECTED['source_sections'], len(source_ids))
    check('source_ids_sequential', source_ids == [f'S{i:02d}' for i in range(1, EXPECTED['source_sections'] + 1)], source_ids)
    source_urls = re.findall(r'^- URL：(https?://\S+)$', index, flags=re.M)
    check('source_url_count_unique', len(source_urls) == EXPECTED['source_sections'] and len(set(source_urls)) == EXPECTED['source_sections'], len(source_urls))
    check('retrieval_date_present', '证据清单（检索日期均为2026-12-29）' in index)

    status_literals = {
        'operating': f'| `operating` | 已建成并有运行证据 | {EXPECTED["status_counts"]["operating"]} |',
        'under_construction': f'| `under_construction` | 在建 | {EXPECTED["status_counts"]["under_construction"]} |',
        'installation_commissioning': f'| `installation_commissioning` | 安装调试 | {EXPECTED["status_counts"]["installation_commissioning"]} |',
        'integrated_trial': f'| `integrated_trial` | 集成调试／试运行 | {EXPECTED["status_counts"]["integrated_trial"]} |',
        'design_planned': f'| `design_planned` | 规划研制或设计 | {EXPECTED["status_counts"]["design_planned"]} |',
    }
    for status, literal in status_literals.items():
        check(f'status_definition:{status}', literal in index)
    check('status_sum_21', sum(EXPECTED['status_counts'].values()) == EXPECTED['master_records'])
    row_status_markers = {
        'operating': '**已建成／有运行证据**',
        'under_construction': '**在建**',
        'installation_commissioning': '**安装调试**',
        'integrated_trial': '**集成调试／试运行**',
        'design_planned': '**规划研制／设计**',
    }
    actual_status_counts = Counter()
    unclassified = []
    for row in rows:
        matched = [status for status, marker in row_status_markers.items() if marker in row]
        if len(matched) == 1:
            actual_status_counts[matched[0]] += 1
        else:
            unclassified.append({'id': row.split('|')[1].strip(), 'matched': matched})
    check('master_rows_exactly_one_status', not unclassified, unclassified)
    check('master_status_counts_recomputed', dict(actual_status_counts) == EXPECTED['status_counts'], dict(actual_status_counts))
    check('master_support_facility_two', sum('`support_facility`' in row for row in rows) == 2)
    check('craft_non_tokamak', any(row.startswith('| D-016') and '非托卡马克' in row and '集成调试／试运行' in row for row in rows))
    check('cfqs_split', any(row.startswith('| D-005') and '已建成／有运行证据' in row for row in rows) and any(row.startswith('| D-012') and '安装调试' in row for row in rows))
    check('best_roles_and_target', any(row.startswith('| D-011') and '项目主导' in row and '技术承担' in row and '预计2027年建成' in row for row in rows))
    check('hh170_planning_q2', any(row.startswith('| D-018') and '正在规划研制' in row and '目标等效Q＞2' in row for row in rows))
    check('sunist2_single_cooperative_row', sum(row.startswith('| D-007') for row in rows) == 1 and any(row.startswith('| D-007') and '合作建设运行' in row for row in rows))
    check('ntst_ctrfr_no_fusion_boundary', '相应实验不发生聚变反应' in index and '不得凭项目名称推定实际聚变反应或中子产生' in index)

    for literal in EXPECTED['required_index_literals']:
        check(f'required_literal:{literal}', literal in index)
    count_corpus = index + '\n' + readme
    old_count_hits = [x for x in EXPECTED['forbidden_count_literals'] if x in count_corpus]
    check('old_count_cascade_absent', not old_count_hits, old_count_hits)
    for literal in EXPECTED['required_readme_literals']:
        check(f'readme_required:{literal}', literal in readme)
    readme_old_hits = [x for x in EXPECTED['forbidden_readme_literals'] if x in readme]
    check('readme_old_ranges_absent', not readme_old_hits, readme_old_hits)
    for literal in EXPECTED['required_confusion_literals']:
        check(f'confusion_required:{literal}', literal in confusion)
    for literal in EXPECTED['verifier_index_literals']:
        check(f'verifier_index_required:{literal}', literal in verifier_index)

    for i in range(1, 15):
        check(f'confusion_C_{i:03d}_once', confusion.count(f'## C-{i:03d} ') == 1)
    for i in range(1, 4):
        check(f'confusion_E_{i:03d}_present', f'E-{i:03d}（2026-12-' in confusion)
    check('e003_limited_not_reversed', '本勘误只纠正地域泛化，**不推翻**C-001关于星火一号项目时间线的核心结论' in confusion)
    baseline_confusion = git_show('ledger/confusion-register.md')
    check('confusion_legacy_byte_prefix_unchanged', confusion.startswith(baseline_confusion))
    appended_confusion = confusion[len(baseline_confusion):] if confusion.startswith(baseline_confusion) else ''
    check('confusion_only_cfedr_section_appended', appended_confusion.lstrip('\n').startswith('## CFEDR核查追加（2026-12-29）'))

    d021_rows = [row for row in rows if row.startswith('| D-021 |')]
    check('d021_exactly_once', len(d021_rows) == 1, len(d021_rows))
    cfedr_row_ids = [row.split('|')[1].strip() for row in rows if 'CFEDR' in row or 'CFETR' in row]
    check('cfedr_only_d021_master_row', cfedr_row_ids == ['D-021'], cfedr_row_ids)
    check('old_cfedr_pending_section_absent', 'CFEDR／CFETR：规划／待核，不列入20项主表' not in index)
    if len(d021_rows) == 1:
        cells = [cell.strip() for cell in d021_rows[0].strip().strip('|').split('|')]
        check('d021_cell_count', len(cells) == 7, len(cells))
        if len(cells) == 7:
            check('d021_id_name', cells[0] == record['record_id'] and cells[1] == record['name'], cells[:2])
            check('d021_institution_role', record['institution_roles'][0]['role'] == 'technical_participant' and '设计／预研技术承担' in cells[2] and '项目法人：待核' in cells[2], cells[2])
            check('d021_device_type', cells[3] == record['device_type'], cells[3])
            expected_status = f'**规划研制／设计**（{record["status_as_of"]}）：{record["status_fact"]}'
            check('d021_status_exact', record['status'] == 'design_planned' and cells[4] == expected_status, cells[4])
            check('d021_plan_exact', cells[5] == record['plan_or_target'], cells[5])
            expected_confidence = f'{record["confidence"]}；{record["source_credibility"]}；{"／".join(record["source_ids"])}'
            check('d021_confidence_sources_exact', cells[6] == expected_confidence, cells[6])
            check('d021_no_roster_link', record.get('master_roster_link') is None and '硕士' not in d021_rows[0])
    cfedr_section = index.split('### 3.2 CFEDR／CFETR：', 1)[-1].split('## 4. 防串位硬边界', 1)[0]
    for field in extract['pending_fields']:
        check(f'cfedr_pending_field:{field}', field in cfedr_section)
    check('cfedr_no_negative_inference', '不据此断言2026年仍未立项' in cfedr_section and '定向检索无结果同样不构成否定证明' in cfedr_section)

    check('new_source_ids_exact', [s['source_id'] for s in extract['new_sources']] == ['S35', 'S36', 'S37', 'S38'])
    for source in extract['new_sources']:
        sid = source['source_id']
        block = source_map.get(sid)
        check(f'{sid}_section_present', block is not None)
        if block is None:
            continue
        check(f'{sid}_publisher_exact', block['publisher'] == source['publisher'], block['publisher'])
        check(f'{sid}_url_exact', f'- URL：{source["url"]}' in block['body'])
        published = source['published_on'] or '页面日期待核'
        metadata = f'- 页面日期：{published}；置信：{source["confidence"]}；来源：{source["source_credibility"]}；类型：`{source["claim_class"]}`。'
        check(f'{sid}_metadata_exact', metadata in block['body'])
        check(f'{sid}_scope_exact', f'- 证据范围：{source["evidence_scope"]}' in block['body'])
        check(f'{sid}_excerpt_exact', f'- 白名单选择性摘录：{source["whitelist_selective_excerpt"]}' in block['body'])
        check(f'{sid}_raw_not_archived', source['raw_content_archived'] is False)
    trace_text = '\n'.join(item['result'] for item in extract['search_trace'])
    check('science_date_trace_corrected', all(x in trace_text for x in ['2025/6/26 11:10:52', '2025-06-26', '2026-12-16', '不将该文作为2026年未立项证据']))
    check('science_date_correction_in_c014', '真实发布日期为2025-06-26，搜索所示2026-12-16不得采用' in confusion)
    check('wrong_science_date_not_in_index', '2026-12-16' not in index)

    for rel, expected in EXPECTED['old_git_blobs'].items():
        actual = git_blob(ROOT / rel)
        check(f'old_blob:{rel}', actual == expected, actual)
    for rel, expected in EXPECTED['roster_sha256'].items():
        actual = sha256(ROSTER / rel)
        check(f'roster_baseline:{rel}', actual == expected, actual)
    for rel, expected in EXPECTED['prior_verifier_sha256'].items():
        actual = sha256(ROOT / rel)
        check(f'prior_verifier_unchanged:{rel}', actual == expected, actual)

    relative_links = re.findall(r'\]\(([^)]+)\)', index)
    local_links = [x for x in relative_links if not urlparse(x).scheme]
    check('internal_links_exist', all((ROOT / 'ledger' / link).is_file() for link in local_links), local_links)
    check('spark_is_link_not_duplicate', index.count('](spark-one-xinghuo.md)') == 1 and not any('星火一号' in row.split('|')[2] for row in rows))

    iteration_corpus = index + '\n' + confusion
    overclaim_hits = [x for x in EXPECTED['forbidden_overclaim_literals'] if x in iteration_corpus]
    check('cfedr_overclaims_absent', not overclaim_hits, overclaim_hits)
    privacy_corpus = index + '\n' + confusion + '\n' + readme + '\n' + extract_path.read_text(encoding='utf-8')
    hits = [x for x in EXPECTED['forbidden_privacy_labels'] if x in privacy_corpus]
    check('privacy_labels_absent', not hits, hits)
    check('privacy_email_absent', not re.findall(r'(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b', privacy_corpus))
    check('privacy_mobile_absent', not re.findall(r'(?<!\d)1[3-9]\d{9}(?!\d)', privacy_corpus))
    raw_files = [str(p.relative_to(ROOT)) for p in ROOT.rglob('*') if p.is_file() and '.git' not in p.parts and p.suffix.lower() in {'.pdf', '.html', '.htm', '.headers', '.cookies'}]
    check('no_raw_source_files_archived', not raw_files, raw_files)
    diff_check = subprocess.run(['git', '-C', str(ROOT), 'diff', '--check', '--', *required], capture_output=True, text=True)
    check('git_diff_check', diff_check.returncode == 0, (diff_check.stdout + diff_check.stderr).strip() or 'clean')

    return {
        'repository_head': repository_head(),
        'target_index_version': CRITERIA['target_index_version'],
        'master_records': len(rows),
        'institution_subjects': EXPECTED['institution_subjects'],
        'source_sections': len(source_ids),
        'status_counts': dict(actual_status_counts),
        'support_facilities': sum('`support_facility`' in row for row in rows),
        'd021_status': record['status'],
        'new_sources_checked': [s['source_id'] for s in extract['new_sources']],
        'old_blobs_checked': len(EXPECTED['old_git_blobs']),
        'roster_files_checked': len(EXPECTED['roster_sha256']),
        'prior_verifier_files_checked': len(EXPECTED['prior_verifier_sha256']),
        'criteria_sha256': sha256(CRITERIA_PATH),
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
        'schema': 'fusion-device-verifier-run/v2',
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
        'schema': 'fusion-device-verifier-run/v2',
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
