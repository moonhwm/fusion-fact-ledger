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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

VERSION = 'v10'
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


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def git_blob(path):
    return subprocess.run(
        ['git', '-C', str(ROOT), 'hash-object', str(path)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def git_show(path):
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


def atomic_write(path, content):
    path = Path(path)
    temp = path.with_name(f'.{path.name}.{uuid.uuid4().hex}.tmp')
    try:
        temp.write_text(content, encoding='utf-8')
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def rows_of(text):
    return [line for line in text.splitlines() if line.startswith('| D-')]


def sources_of(text):
    pattern = re.compile(r'^### (S\d{2}) · ([^\n]+)\n\n(.*?)(?=^### S\d{2} · |\Z)', flags=re.M | re.S)
    matches = list(pattern.finditer(text))
    return matches, {m.group(1): {'publisher': m.group(2).strip(), 'body': m.group(3)} for m in matches}


def execute():
    required = [
        'README.md', 'ledger/device-institute-index.md', 'ledger/confusion-register.md',
        'verifier/README.md', 'verifier/v10/criteria.json', 'verifier/v10/verify.py',
        *EXPECTED['prior_run_sha256'].keys(),
    ]
    for rel in required:
        check(f'exists:{rel}', (ROOT / rel).is_file())
    index = (ROOT / 'ledger/device-institute-index.md').read_text(encoding='utf-8')
    confusion = (ROOT / 'ledger/confusion-register.md').read_text(encoding='utf-8')
    readme = (ROOT / 'README.md').read_text(encoding='utf-8')
    verifier_index = (ROOT / 'verifier/README.md').read_text(encoding='utf-8')
    run_index = (RUNS / 'index.jsonl').read_text(encoding='utf-8')

    for rel, expected in EXPECTED['sha256'].items():
        actual = sha256(ROOT / rel)
        check(f'iteration_sha256:{rel}', actual == expected, actual)

    extract_spec = CRITERIA['evidence_extract']
    extract_path = Path(extract_spec['path'])
    check('evidence_extract_exists', extract_path.is_file())
    check('evidence_extract_sha256', sha256(extract_path) == extract_spec['sha256'], sha256(extract_path))
    extract = json.loads(extract_path.read_text(encoding='utf-8'))
    for key in ['build_script', 'build_result']:
        spec = CRITERIA[key]
        path = Path(spec['path'])
        check(f'{key}_exists', path.is_file())
        check(f'{key}_sha256', sha256(path) == spec['sha256'], sha256(path))
    build_result = json.loads(Path(CRITERIA['build_result']['path']).read_text(encoding='utf-8'))
    expected_counts = {
        'master_records': EXPECTED['master_records'],
        'institution_subjects': EXPECTED['institution_subjects'],
        'source_sections': EXPECTED['source_sections'],
        **EXPECTED['status_counts'],
    }
    check('build_result_status', build_result.get('status') == 'built', build_result.get('status'))
    check('build_result_data_cutoff', build_result.get('data_cutoff') == '2026-12-30')
    check('build_result_records', build_result.get('records') == ['D-024'], build_result.get('records'))
    check('build_result_decision', build_result.get('decision') == 'existing_record_evidence_extension_operating_unchanged')
    check('build_result_new_records_created', build_result.get('new_records_created') is False)
    check('build_result_base', build_result.get('base_head') == CRITERIA['iteration_commit'])
    check('build_result_tree', build_result.get('base_tree') == CRITERIA['base_tree'])
    check('build_result_remote_base', build_result.get('remote_base_head') == CRITERIA['remote_base_head'])
    check('build_result_counts', build_result.get('counts') == expected_counts, build_result.get('counts'))
    check('build_result_extract_binding', build_result.get('evidence_extract_sha256') == extract_spec['sha256'])
    check('build_result_privacy', build_result.get('privacy') == {
        'selection_only': True,
        'raw_html_archived': False,
        'raw_pdf_archived': False,
        'personal_or_contact_fields_retained': False,
        'unexpected_fields_retained': False,
    }, build_result.get('privacy'))
    for absolute, output in build_result.get('outputs', {}).items():
        path = Path(absolute)
        check(f'build_output_current:{path.name}', path.is_file() and sha256(path) == output['sha256'], sha256(path) if path.is_file() else 'missing')

    decision = extract['decision']
    records = extract['records']
    record_map = {record['record_id']: record for record in records}
    check('extract_base_commit', extract['base_head'] == CRITERIA['iteration_commit'], extract['base_head'])
    check('extract_base_tree', extract['base_tree'] == CRITERIA['base_tree'], extract['base_tree'])
    check('extract_remote_base_commit', extract['remote_base_head'] == CRITERIA['remote_base_head'], extract['remote_base_head'])
    check('extract_decision_records', decision.get('record_ids') == ['D-024'] and list(record_map) == ['D-024'])
    check('extract_decision_action', decision.get('action') == 'existing_record_evidence_extension_operating_unchanged' and decision.get('new_records_created') is False)
    check('extract_record_status', records[0]['status'] == 'operating')
    check('extract_decision_counts', {
        'master_records': decision.get('master_records_after'),
        'institution_subjects': decision.get('institution_subjects_after'),
        'source_sections': decision.get('sources_after'),
        'operating': decision.get('operating_after'),
        'under_construction': decision.get('under_construction_after'),
        'installation_commissioning': decision.get('installation_commissioning_after'),
        'integrated_trial': decision.get('integrated_trial_after'),
        'design_planned': decision.get('design_planned_after'),
    } == expected_counts)
    check('extract_baseline_counts', [
        decision.get('master_records_before'), decision.get('institution_subjects_before'),
        decision.get('sources_before'), decision.get('operating_before'),
        decision.get('under_construction_before'), decision.get('installation_commissioning_before'),
        decision.get('integrated_trial_before'), decision.get('design_planned_before'),
    ] == [25, 17, 68, 13, 5, 2, 1, 4])
    pending = extract.get('pending_fields', {})
    check('extract_pending_fields', list(pending) == ['D-024'] and len(pending['D-024']) == 5, pending)
    check('extract_review_date', extract.get('suggested_review_date') == '2027-06-30', extract.get('suggested_review_date'))
    check('extract_data_cutoff', extract.get('data_cutoff') == '2026-12-30')
    check('extract_privacy_whitelist', extract.get('privacy') == {
        'selection_only': True,
        'raw_html_archived': False,
        'raw_pdf_archived': False,
        'personal_or_contact_fields_retained': False,
        'unexpected_fields_retained': False,
    }, extract.get('privacy'))

    rows = rows_of(index)
    ids = [line.split('|')[1].strip() for line in rows]
    check('master_row_count', len(rows) == EXPECTED['master_records'], len(rows))
    check('master_ids_sequential', ids == [f'D-{i:03d}' for i in range(1, EXPECTED['master_records'] + 1)], ids)
    confusion_without_negated_d026 = confusion.replace('不创建D-026', '')
    check('no_d026_created', 'D-026' not in index and 'D-026' not in confusion_without_negated_d026)
    check('institution_subject_count_literal', f'{EXPECTED["master_records"]}项装置／设施、{EXPECTED["institution_subjects"]}个机构主体' in index)
    source_matches, source_map = sources_of(index)
    source_ids = [m.group(1) for m in source_matches]
    check('source_section_count', len(source_ids) == EXPECTED['source_sections'], len(source_ids))
    check('source_ids_sequential', source_ids == [f'S{i:02d}' for i in range(1, EXPECTED['source_sections'] + 1)], source_ids)
    source_urls = re.findall(r'^- URL：(https?://\S+)$', index, flags=re.M)
    check('source_url_count_unique', len(source_urls) == EXPECTED['source_sections'] and len(set(source_urls)) == EXPECTED['source_sections'], len(source_urls))
    check('retrieval_dates_present', '证据清单（S01～S38检索日期为2026-12-29；S39～S72检索日期为2026-12-30）' in index)

    status_literals = {
        'operating': f'| `operating` | 已建成并有运行证据 | {EXPECTED["status_counts"]["operating"]} |',
        'under_construction': f'| `under_construction` | 在建 | {EXPECTED["status_counts"]["under_construction"]} |',
        'installation_commissioning': f'| `installation_commissioning` | 安装调试 | {EXPECTED["status_counts"]["installation_commissioning"]} |',
        'integrated_trial': f'| `integrated_trial` | 集成调试／试运行 | {EXPECTED["status_counts"]["integrated_trial"]} |',
        'design_planned': f'| `design_planned` | 规划研制或设计 | {EXPECTED["status_counts"]["design_planned"]} |',
    }
    for status, literal in status_literals.items():
        check(f'status_definition:{status}', literal in index)
    check('status_sum_25', sum(EXPECTED['status_counts'].values()) == EXPECTED['master_records'])
    markers = {
        'operating': '**已建成／有运行证据**', 'under_construction': '**在建**',
        'installation_commissioning': '**安装调试**', 'integrated_trial': '**集成调试／试运行**',
        'design_planned': '**规划研制／设计**',
    }
    actual_status_counts = Counter()
    unclassified = []
    for row in rows:
        matched = [status for status, marker in markers.items() if marker in row]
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
    check('sunist2_single_cooperative_row', sum(row.startswith('| D-007') for row in rows) == 1)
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

    for i in range(1, 24):
        check(f'confusion_C_{i:03d}_once', confusion.count(f'## C-{i:03d} ') == 1)
    check('confusion_C_024_absent', '## C-024 ' not in confusion)
    for i in range(1, 5):
        check(f'confusion_E_{i:03d}_present', f'E-{i:03d}（2026-12-' in confusion)
    check('e003_limited_not_reversed', '本勘误只纠正地域泛化，**不推翻**C-001关于星火一号项目时间线的核心结论' in confusion)
    baseline_confusion = git_show('ledger/confusion-register.md')
    check('confusion_legacy_byte_prefix_unchanged', confusion.startswith(baseline_confusion))
    appended_confusion = confusion[len(baseline_confusion):] if confusion.startswith(baseline_confusion) else ''
    check('confusion_only_hhmax_appended', appended_confusion.lstrip('\n').startswith('## HHMAX-901形成区实验追加（2026-12-30）') and appended_confusion.count('## C-023 ') == 1)
    baseline_verifier_index = git_show('verifier/README.md')
    check('verifier_index_append_only', verifier_index.startswith(baseline_verifier_index))
    baseline_run_index = git_show('verifier/runs/index.jsonl')
    check('run_index_append_only', run_index.startswith(baseline_run_index))
    baseline_run_lines = baseline_run_index.splitlines()
    current_run_lines = run_index.splitlines()
    check('run_index_prior_entries_intact', len(current_run_lines) >= len(baseline_run_lines) and current_run_lines[:len(baseline_run_lines)] == baseline_run_lines)
    try:
        parsed_run_entries = [json.loads(line) for line in current_run_lines if line.strip()]
        run_index_valid = all(all(key in entry for key in ['timestamp', 'version', 'status', 'exit_code', 'command', 'run_file']) for entry in parsed_run_entries)
    except Exception:
        run_index_valid = False
    check('run_index_jsonl_valid', run_index_valid)

    baseline_index = git_show('ledger/device-institute-index.md')
    baseline_rows = {row.split('|')[1].strip(): row for row in rows_of(baseline_index)}
    current_rows = {row.split('|')[1].strip(): row for row in rows}
    check('baseline_master_row_count_25', len(baseline_rows) == 25, len(baseline_rows))
    legacy_ids = [f'D-{i:03d}' for i in range(1, 26) if i != 24]
    for record_id in legacy_ids:
        check(f'legacy_master_row_unchanged:{record_id}', current_rows.get(record_id) == baseline_rows.get(record_id))
    _, baseline_source_map = sources_of(baseline_index)
    check('baseline_source_count_68', len(baseline_source_map) == 68, len(baseline_source_map))
    for source_id in [f'S{i:02d}' for i in range(1, 69)]:
        current = source_map.get(source_id)
        baseline = baseline_source_map.get(source_id)
        unchanged = current is not None and baseline is not None and current['publisher'] == baseline['publisher'] and current['body'].rstrip('\n') == baseline['body'].rstrip('\n')
        check(f'legacy_source_unchanged:{source_id}', unchanged)

    record = record_map['D-024']
    matching = [row for row in rows if row.startswith('| D-024 |')]
    check('d024_exactly_once', len(matching) == 1, len(matching))
    if len(matching) == 1:
        cells = [cell.strip() for cell in matching[0].strip().strip('|').split('|')]
        check('d024_cell_count', len(cells) == 7, len(cells))
        if len(cells) == 7:
            check('d024_id_name', cells[0] == 'D-024' and cells[1] == record['name'], cells[:2])
            roles = record['institution_roles']
            check('d024_institution_roles', [role['role'] for role in roles] == ['project_lead'] and cells[2] == '<br>'.join(role['display'] for role in roles), cells[2])
            check('d024_collaborator_not_device_owner', len(roles) == 1 and '中山大学' not in cells[2])
            check('d024_device_type', cells[3] == record['device_type'], cells[3])
            expected_status = f'**已建成／有运行证据**（{record["status_as_of"]}）：{record["status_fact"]}'
            check('d024_status_exact', cells[4] == expected_status, cells[4])
            check('d024_plan_exact', cells[5] == record['plan_or_target'], cells[5])
            expected_confidence = f'{record["confidence"]}；{record["source_credibility"]}；{"／".join(record["source_ids"])}'
            check('d024_confidence_sources_exact', cells[6] == expected_confidence, cells[6])
            check('d024_no_roster_link', record.get('master_roster_link') is None and '硕士' not in matching[0])
            check('d024_500_bound_to_power_prototype', '电源系统样机在真实装置工况下完成超过500次放电和等离子体电离实验' in cells[4])
            check('d024_formation_power_diagnostics_experiment', all(x in cells[4] for x in ['角箍缩脉冲电源完成下线并陆续安装', '峰值电流上升率40kA/μs', '朗缪尔三探针完成安装并投入实测', '形成区诊断系统全面建成', '形成区等离子体物理实验验证阶段']))
            check('d024_frc_not_complete', '不表示已完成整机FRC形成、加速、对撞或聚变反应' in cells[4])
            check('d024_future_formation_preserved', all(x in cells[5] for x in ['待系统运行稳定后启动形成区FRC等离子体形成实验', '加速区、融合区电源及全物理过程实验为后续安排']))
            check('d024_parameters_company_self_report', all(x in cells[5] for x in ['单次放电脉冲不超过1ms', '最大采样率1MS/s', '时间分辨率≤1μs', '企业自述技术参数']))
            check('d024_conference_not_independent', all(x in cells[5] for x in ['约200km/s喷射速度', 'Grad–Shafranov模拟', '不升级为独立论文或第三方复现']))
            check('d024_pending_fields_visible', all(x in cells[5] for x in ['页面发布日期', '升级完成边界', '最新FRC实验周期', '整机重复运行与独立复现待核']))
            check('d024_no_whole_device_500_claim', '500次整机FRC' not in matching[0])
    check('d024_sources_exact', record['source_ids'] == ['S51', 'S52', 'S53', 'S54', 'S55', 'S69', 'S70', 'S71', 'S72'])
    check('d021_d025_frozen', current_rows.get('D-021') == baseline_rows.get('D-021') and current_rows.get('D-025') == baseline_rows.get('D-025'))
    check('d002_hl3_row_frozen', current_rows.get('D-002') == baseline_rows.get('D-002'))
    check('d024_queue_resolution', '形成区电源、诊断与等离子体物理实验验证已补' in index and '独立复现未闭合' in index)
    check('hl2m_remains_alias_not_new_device', 'HL-2M已归并D-002' in index and '中国环流三号（HL-3；原名中国环流器二号M／HL-2M）' in index)
    check('roster_verifier_explicitly_isolated', '装置与招生入口只有在同一官方证据链闭合时才连接' in index and '不生成“择校v7通过”结论' in index)
    check('energy_power_professional_degree_excluded', '当前择校范围继续排除085800能源动力专业学位硕士' in index)

    expected_new_source_ids = [f'S{i:02d}' for i in range(69, 73)]
    check('new_source_ids_exact', [s['source_id'] for s in extract['new_sources']] == expected_new_source_ids)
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
        check(f'{sid}_date_basis_exact', f'- 日期口径：{source["published_on_basis"]}' in block['body'])
        check(f'{sid}_access_mode_exact', f'- 访问方式：{source["access_mode"]}' in block['body'])
        check(f'{sid}_scope_exact', f'- 证据范围：{source["evidence_scope"]}' in block['body'])
        check(f'{sid}_excerpt_exact', f'- 白名单选择性摘录：{source["whitelist_selective_excerpt"]}' in block['body'])
        check(f'{sid}_raw_not_archived', source['raw_content_archived'] is False)
    new_source_map = {source['source_id']: source for source in extract['new_sources']}
    expected_dates = {'S69': None, 'S70': None, 'S71': None, 'S72': None}
    check('new_source_dates_pending_exact', {sid: new_source_map[sid]['published_on'] for sid in expected_new_source_ids} == expected_dates)
    expected_tiers = {'S69': 'E3', 'S70': 'E3', 'S71': 'E3', 'S72': 'E3'}
    check('new_source_evidence_tiers_exact', {sid: new_source_map[sid]['evidence_tier'] for sid in expected_new_source_ids} == expected_tiers)
    expected_access = {
        'S69': 'direct_page_opened; publication_date_pending; whitelist_selective_fields_only',
        'S70': 'direct_page_opened; publication_date_pending; whitelist_selective_fields_only',
        'S71': 'direct_page_opened; event_date_separate_from_publication_date; whitelist_selective_fields_only',
        'S72': 'direct_page_opened; company_conference_self_report; whitelist_selective_fields_only',
    }
    check('new_source_access_modes_exact', {sid: new_source_map[sid]['access_mode'] for sid in expected_new_source_ids} == expected_access)
    check('s69_prototype_count_and_power_rate', all(x in new_source_map['S69']['evidence_scope'] for x in ['电源系统样机', '超过500次放电和等离子体电离实验', '40kA/μs', '不等于500次整机FRC形成实验', '待运行稳定后启动形成区FRC等离子体形成实验']))
    check('s70_diagnostics_parameters_and_boundary', all(x in new_source_map['S70']['evidence_scope'] for x in ['1ms', '1MS/s', '≤1μs', '不证明已经完成FRC形成', '不升级为中山大学拥有或运行装置', '不自动连接硕士入口']))
    check('s71_subsystems_and_future_experiment', all(x in new_source_map['S71']['evidence_scope'] for x in ['核心子部件均已完成验证', '进入形成区等离子体物理实验验证阶段', '后续将启动FRC形成、加速及对撞融合']))
    check('s72_company_conference_not_independent', all(x in new_source_map['S72']['evidence_scope'] for x in ['约200km/s', 'Grad–Shafranov', '不升级为独立论文、第三方复现']))
    check('new_sources_company_self_report', all(new_source_map[sid]['claim_class'] == 'company_self_report' for sid in expected_new_source_ids))
    trace_text = '\n'.join(item['result'] for item in extract['search_trace'])
    check('independent_reproduction_not_closed_not_negative_proof', '本轮未形成独立论文或第三方实验复现闭环' in trace_text and '不写成没有论文或没有第三方研究' in trace_text)
    check('publication_dates_not_invented', 'Unknown Date' in trace_text and '第三方转述日期不冒充公司页面发布日' in trace_text)
    check('unexpected_fields_not_archived', '未转录、未归档' in trace_text and '原始网页、图片、响应字段及无分类价值字段均未归档' in trace_text)
    check('top3_likely_wrong_present', len(extract.get('top3_likely_wrong', [])) == 3)
    for key in ['claims_register', 'register_script', 'evidence_register_result']:
        spec = CRITERIA[key]
        path = Path(spec['path'])
        check(f'{key}_exists', path.is_file())
        check(f'{key}_sha256', path.is_file() and sha256(path) == spec['sha256'], sha256(path) if path.is_file() else 'missing')
    register_result = json.loads(Path(CRITERIA['evidence_register_result']['path']).read_text(encoding='utf-8'))
    check('evidence_register_data_cutoff', register_result.get('data_cutoff') == '2026-12-30')
    check('evidence_register_errors_empty', register_result['errors'] == [] and register_result['stats']['error_count'] == 0, register_result['errors'])
    check('evidence_register_ten_medium', register_result['stats']['total'] == 10 and register_result['stats']['by_confidence']['Medium'] == 10, register_result['stats'])
    check('evidence_register_public_urls', register_result['stats']['no_public_url'] == 0)
    for deferred in extract.get('deferred_materials', []):
        check(f'deferred_material_not_in_index:{deferred["title"]}', deferred['title'] not in index)

    for rel, expected in EXPECTED['old_git_blobs'].items():
        actual = git_blob(ROOT / rel)
        check(f'old_blob:{rel}', actual == expected, actual)
    for rel, expected in EXPECTED['roster_sha256'].items():
        actual = sha256(ROSTER / rel)
        check(f'roster_baseline:{rel}', actual == expected, actual)
    for rel, expected in EXPECTED['prior_verifier_sha256'].items():
        actual = sha256(ROOT / rel)
        check(f'prior_verifier_unchanged:{rel}', actual == expected, actual)
    for rel, expected in EXPECTED['prior_run_sha256'].items():
        actual = sha256(ROOT / rel)
        check(f'prior_run_unchanged:{rel}', actual == expected, actual)

    relative_links = re.findall(r'\]\(([^)]+)\)', index)
    local_links = [x for x in relative_links if not urlparse(x).scheme]
    check('internal_links_exist', all((ROOT / 'ledger' / link).is_file() for link in local_links), local_links)
    check('spark_is_link_not_duplicate', index.count('](spark-one-xinghuo.md)') == 1 and not any('星火一号' in row.split('|')[2] for row in rows))
    privacy_corpus = '\n'.join([
        index, confusion, readme, extract_path.read_text(encoding='utf-8'),
        Path(CRITERIA['claims_register']['path']).read_text(encoding='utf-8'),
        Path(CRITERIA['evidence_register_result']['path']).read_text(encoding='utf-8'),
    ])
    hits = [x for x in EXPECTED['forbidden_privacy_labels'] if x in privacy_corpus]
    check('privacy_labels_absent', not hits, hits)
    check('privacy_email_absent', not re.findall(r'(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b', privacy_corpus))
    check('privacy_mobile_absent', not re.findall(r'(?<![A-Za-z0-9])1[3-9]\d{9}(?![A-Za-z0-9])', privacy_corpus))
    raw_files = [str(p.relative_to(ROOT)) for p in ROOT.rglob('*') if p.is_file() and '.git' not in p.parts and p.suffix.lower() in {'.pdf', '.html', '.htm', '.headers', '.cookies'}]
    check('no_raw_source_files_archived', not raw_files, raw_files)
    overclaim_hits = [x for x in EXPECTED['forbidden_overclaim_literals'] if x in index + '\n' + readme + '\n' + confusion]
    check('overclaim_literals_absent', not overclaim_hits, overclaim_hits)
    diff_check = subprocess.run(['git', '-C', str(ROOT), 'diff', '--check'], capture_output=True, text=True)
    check('git_diff_check', diff_check.returncode == 0, (diff_check.stdout + diff_check.stderr).strip() or 'clean')

    return {
        'repository_head': repository_head(),
        'target_index_version': CRITERIA['target_index_version'],
        'data_cutoff': '2026-12-30',
        'master_records': len(rows),
        'institution_subjects': EXPECTED['institution_subjects'],
        'source_sections': len(source_ids),
        'status_counts': dict(actual_status_counts),
        'support_facilities': sum('`support_facility`' in row for row in rows),
        'd002_status': 'operating',
        'd021_status': 'design_planned',
        'd024_status': 'operating',
        'd025_status': 'under_construction',
        'new_records_created': False,
        'new_sources_checked': [s['source_id'] for s in extract['new_sources']],
        'legacy_master_rows_checked': len(legacy_ids),
        'legacy_sources_checked': 68,
        'old_blobs_checked': len(EXPECTED['old_git_blobs']),
        'roster_files_checked': len(EXPECTED['roster_sha256']),
        'prior_verifier_files_checked': len(EXPECTED['prior_verifier_sha256']),
        'prior_runs_checked': len(EXPECTED['prior_run_sha256']),
        'criteria_sha256': sha256(CRITERIA_PATH),
    }


def persist(result):
    RUNS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone(timedelta(hours=8))).strftime('%Y%m%dT%H%M%S%z')
    path = RUNS / f'{stamp}_{VERSION}_{result["status"].lower()}_{uuid.uuid4().hex[:8]}.json'
    result['run_file'] = str(path.relative_to(ROOT))
    atomic_write(path, json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    index_entry = {k: result[k] for k in [
        'timestamp', 'version', 'status', 'exit_code', 'command',
        'duration_ms', 'checks_total', 'checks_passed', 'checks_failed', 'run_file',
    ]}
    with (RUNS / 'index.jsonl').open('a', encoding='utf-8') as handle:
        handle.write(json.dumps(index_entry, ensure_ascii=False) + '\n')
    return path


exit_code = 2
try:
    values = execute()
    failed = [c for c in checks if not c['passed']]
    exit_code = 1 if failed else 0
    result = {
        'schema': 'fusion-device-verifier-run/v10',
        'data_cutoff': '2026-12-30',
        'timestamp': now(),
        'started_at': STARTED.isoformat(timespec='milliseconds'),
        'version': VERSION,
        'iteration_commit': CRITERIA['iteration_commit'],
        'remote_base_head': CRITERIA['remote_base_head'],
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
        'schema': 'fusion-device-verifier-run/v10',
        'data_cutoff': '2026-12-30',
        'timestamp': now(),
        'started_at': STARTED.isoformat(timespec='milliseconds'),
        'version': VERSION,
        'iteration_commit': CRITERIA['iteration_commit'],
        'remote_base_head': CRITERIA['remote_base_head'],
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
print(json.dumps({
    'status': result['status'], 'version': VERSION,
    'checks_total': result['checks_total'], 'checks_passed': result['checks_passed'],
    'checks_failed': result['checks_failed'], 'exit_code': exit_code,
    'run_file': result['run_file'], 'errors': result['errors'],
}, ensure_ascii=False, indent=2))
raise SystemExit(exit_code)
