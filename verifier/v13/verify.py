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

VERSION = 'v13'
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
        'verifier/README.md', 'verifier/v13/criteria.json', 'verifier/v13/verify.py',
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
    check('build_result_records', build_result.get('records') == ['D-002'], build_result.get('records'))
    check('build_result_decision', build_result.get('decision') == 'existing_record_upgrade_engineering_and_name_evidence_extension_operating_unchanged')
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
    check('extract_decision_records', decision.get('record_ids') == ['D-002'] and list(record_map) == ['D-002'])
    check('extract_decision_action', decision.get('action') == 'existing_record_upgrade_engineering_and_name_evidence_extension_operating_unchanged' and decision.get('new_records_created') is False)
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
    ] == [25, 17, 76, 13, 5, 2, 1, 4])
    pending = extract.get('pending_fields', {})
    check('extract_pending_fields', list(pending) == ['D-002'] and len(pending['D-002']) == 5, pending)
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
    check('retrieval_dates_present', '证据清单（S01～S38检索日期为2026-12-29；S39～S79检索日期为2026-12-30）' in index)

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

    for i in range(1, 27):
        check(f'confusion_C_{i:03d}_once', confusion.count(f'## C-{i:03d} ') == 1)
    check('confusion_C_027_absent', '## C-027 ' not in confusion)
    for i in range(1, 5):
        check(f'confusion_E_{i:03d}_present', f'E-{i:03d}（2026-12-' in confusion)
    check('e003_limited_not_reversed', '本勘误只纠正地域泛化，**不推翻**C-001关于星火一号项目时间线的核心结论' in confusion)
    baseline_confusion = git_show('ledger/confusion-register.md')
    check('confusion_legacy_byte_prefix_unchanged', confusion.startswith(baseline_confusion))
    appended_confusion = confusion[len(baseline_confusion):] if confusion.startswith(baseline_confusion) else ''
    check('confusion_only_hl3_upgrade_appended', appended_confusion.lstrip('\n').startswith('## HL-3名称与2026年升级工程节点追加（2026-12-30）') and appended_confusion.count('## C-026 ') == 1)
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
    legacy_ids = [f'D-{i:03d}' for i in range(1, 26) if i != 2]
    for record_id in legacy_ids:
        check(f'legacy_master_row_unchanged:{record_id}', current_rows.get(record_id) == baseline_rows.get(record_id))
    _, baseline_source_map = sources_of(baseline_index)
    check('baseline_source_count_76', len(baseline_source_map) == 76, len(baseline_source_map))
    legacy_source_ids = [f'S{i:02d}' for i in range(1, 77) if i not in {64}]
    check('legacy_source_ids_75', len(legacy_source_ids) == 75, len(legacy_source_ids))
    for source_id in legacy_source_ids:
        current = source_map.get(source_id)
        baseline = baseline_source_map.get(source_id)
        unchanged = current is not None and baseline is not None and current['publisher'] == baseline['publisher'] and current['body'].rstrip('\n') == baseline['body'].rstrip('\n')
        check(f'legacy_source_unchanged:{source_id}', unchanged)

    record = record_map['D-002']
    matching = [row for row in rows if row.startswith('| D-002 |')]
    check('d002_exactly_once', len(matching) == 1, len(matching))
    if len(matching) == 1:
        cells = [cell.strip() for cell in matching[0].strip().strip('|').split('|')]
        check('d002_cell_count', len(cells) == 7, len(cells))
        if len(cells) == 7:
            check('d002_id_name', cells[0] == 'D-002' and cells[1] == record['name'], cells[:2])
            roles = record['institution_roles']
            check('d002_institution_roles', [role['role'] for role in roles] == ['owner_operator'] and cells[2] == '<br>'.join(role['display'] for role in roles), cells[2])
            check('d002_device_type', cells[3] == record['device_type'], cells[3])
            expected_status = f'**已建成／有运行证据**（{record["status_as_of"]}）：{record["status_fact"]}'
            check('d002_status_exact', cells[4] == expected_status, cells[4])
            check('d002_plan_exact', cells[5] == record['plan_or_target'], cells[5])
            expected_confidence = f'{record["confidence"]}；{record["source_credibility"]}；{"／".join(record["source_ids"])}'
            check('d002_confidence_sources_exact', cells[6] == expected_confidence, cells[6])
            check('d002_no_roster_link', record.get('master_roster_link') is None and '硕士' not in matching[0])
            baseline_cells = [cell.strip() for cell in baseline_rows['D-002'].strip().strip('|').split('|')]
            check('d002_institution_type_frozen', cells[2] == baseline_cells[2] and cells[3] == baseline_cells[3])
            check('d002_hl2m_alias_frozen', cells[1] == baseline_cells[1])
            check('d002_operating_and_2025_results_preserved', cells[4].startswith('**已建成／有运行证据**（2026-12-30）：2020年自主设计建造') and all(x in cells[4] for x in ['1.17亿度', '1.6亿度', '10^20量级', '闭环磁控制']))
            check('d002_engineering_nodes_layered', all(x in cells[4] for x in ['2026年8月科技日报与人民网四川频道', '14台大型储罐', '2026年9月川观新闻', '300MVA/3000MJ', 'confB工程节点', '不等于低温系统整体建成、整机升级完成、竣工环保验收或新一轮等离子体实验']))
            check('d002_name_month_and_notice_closed_exact_day_pending', all(x in cells[5] for x in ['2023年9月', '西物办发〔2023〕8号', 'HL-2M变更为HL-3', '具体生效日仍待核']))
            check('d002_pending_technical_fields_preserved', all(x in cells[5] for x in ['升级改造完成与竣工环保验收', '2026年升级后最新实验周期及参数', '2027年DT实际实施与实测结果', '院方／中核原文继续待核']))
    check('d002_sources_exact', record['source_ids'] == ['S09', 'S10', 'S11', 'S46', 'S47', 'S59', 'S60', 'S61', 'S62', 'S63', 'S64', 'S77', 'S78', 'S79'])
    check('d021_d025_frozen', current_rows.get('D-021') == baseline_rows.get('D-021') and current_rows.get('D-025') == baseline_rows.get('D-025'))
    check('d024_hhmax_row_frozen', current_rows.get('D-024') == baseline_rows.get('D-024'))
    check('d002_queue_resolution', all(x in index for x in ['已补2023年9月更名通知名称与文号', '2026年低温罐区与供电移交媒体节点', '续核具体生效日', '工程节点院方／中核原文', '媒体节点不升级为整机完成或当前结果']))
    check('hl2m_remains_alias_not_new_device', 'HL-2M已归并D-002' in index and '中国环流三号（HL-3；原名中国环流器二号M／HL-2M）' in index)
    check('roster_verifier_explicitly_isolated', '装置与招生入口只有在同一官方证据链闭合时才连接' in index and '不生成“择校v7通过”结论' in index)
    check('energy_power_professional_degree_excluded', '当前择校范围继续排除085800能源动力专业学位硕士' in index)

    expected_modified_source_ids = ['S64']
    check('modified_source_ids_exact', [s['source_id'] for s in extract['modified_sources']] == expected_modified_source_ids)
    for source in extract['modified_sources']:
        sid = source['source_id']
        block = source_map.get(sid)
        baseline = baseline_source_map.get(sid)
        check(f'{sid}_section_present', block is not None and baseline is not None)
        if block is None or baseline is None:
            continue
        check(f'{sid}_publisher_exact', block['publisher'] == source['publisher'] == baseline['publisher'])
        check(f'{sid}_url_exact', f'- URL：{source["url"]}' in block['body'] and f'- URL：{source["url"]}' in baseline['body'])
        metadata = f'- 页面日期：{source["published_on"]}；置信：{source["confidence"]}；来源：{source["source_credibility"]}；类型：`{source["claim_class"]}`。'
        check(f'{sid}_metadata_exact', metadata in block['body'])
        check(f'{sid}_date_basis_exact', f'- 日期口径：{source["published_on_basis"]}' in block['body'])
        check(f'{sid}_access_mode_exact', f'- 访问方式：{source["access_mode"]}' in block['body'])
        check(f'{sid}_scope_exact', f'- 证据范围：{source["evidence_scope"]}' in block['body'])
        check(f'{sid}_excerpt_exact', f'- 白名单选择性摘录：{source["whitelist_selective_excerpt"]}' in block['body'])
        check(f'{sid}_raw_not_archived', source['raw_content_archived'] is False)
        check(f'{sid}_date_and_class_frozen', source['published_on'] == '2025-09' and source['claim_class'] == 'regulatory_filing')
    modified_source_map = {source['source_id']: source for source in extract['modified_sources']}
    s64 = modified_source_map['S64']
    check('s64_official_pdf_whitelist_only', s64['evidence_tier'] == 'E1' and s64['access_mode'] == 'search_result_official_pdf_whitelist; raw_pdf_not_opened_not_archived')
    check('s64_name_notice_fields_exact', all(x in s64['evidence_scope'] + s64['whitelist_selective_excerpt'] for x in ['2023年9月', '关于规范中国环流三号装置中英文名称的通知', '西物办发〔2023〕8号', '中国环流器二号M', '中国环流三号', 'HL-2M', 'HL-3']))
    check('s64_exact_day_not_invented', '具体生效日' in s64['evidence_scope'] and not re.search(r'2023年9月\d{1,2}日', s64['evidence_scope'] + s64['whitelist_selective_excerpt']))
    check('s64_dt_targets_remain_planned', all(x in s64['evidence_scope'] for x in ['2027年DT实验规划', '3MA', '3T', '10MW级聚变功率', '不写成当前实测、当前DT运行或升级完成']))

    expected_new_source_ids = ['S77', 'S78', 'S79']
    check('new_source_ids_exact', [s['source_id'] for s in extract['new_sources']] == expected_new_source_ids)
    for source in extract['new_sources']:
        sid = source['source_id']
        block = source_map.get(sid)
        check(f'{sid}_section_present', block is not None)
        if block is None:
            continue
        check(f'{sid}_publisher_exact', block['publisher'] == source['publisher'], block['publisher'])
        check(f'{sid}_url_exact', f'- URL：{source["url"]}' in block['body'])
        metadata = f'- 页面日期：{source["published_on"]}；置信：{source["confidence"]}；来源：{source["source_credibility"]}；类型：`{source["claim_class"]}`。'
        check(f'{sid}_metadata_exact', metadata in block['body'])
        check(f'{sid}_date_basis_exact', f'- 日期口径：{source["published_on_basis"]}' in block['body'])
        check(f'{sid}_access_mode_exact', f'- 访问方式：{source["access_mode"]}' in block['body'])
        check(f'{sid}_scope_exact', f'- 证据范围：{source["evidence_scope"]}' in block['body'])
        check(f'{sid}_excerpt_exact', f'- 白名单选择性摘录：{source["whitelist_selective_excerpt"]}' in block['body'])
        check(f'{sid}_raw_not_archived', source['raw_content_archived'] is False)
        check(f'{sid}_media_tier_and_class', source['evidence_tier'] == 'E4' and source['claim_class'] == 'media_report')
    new_source_map = {source['source_id']: source for source in extract['new_sources']}
    check('s77_s78_tank_node_cross_checked', all(new_source_map[sid]['published_on'] == '2026-08-07' and '14台大型储罐' in new_source_map[sid]['evidence_scope'] and '全部安装就位' in new_source_map[sid]['evidence_scope'] for sid in ['S77', 'S78']))
    check('s77_s78_no_overclaim', all(all(x in new_source_map[sid]['evidence_scope'] for x in ['不证明低温系统整体建成' if sid == 'S77' else '不升级为院方／中核原文', '整机升级完成', '竣工环保验收']) for sid in ['S77', 'S78']))
    s79 = new_source_map['S79']
    check('s79_handover_and_phase_exact', s79['published_on'] == '2026-09-12' and all(x in s79['evidence_scope'] for x in ['300MVA/3000MJ', '顺利完成移交', '首个完成移交的系统', '逐步向系统联调阶段迈进']))
    check('s79_ratings_not_measurements', all(x in s79['evidence_scope'] for x in ['额定容量和额定释能目标', '不写成实测输出', '不等于系统联调完成', '脉冲工况试验已经实施', '新一轮等离子体实验']))
    trace_text = '\n'.join(item['result'] for item in extract['search_trace'])
    check('official_original_search_limit_preserved', '定向检索未返回' in trace_text and '不等于项目或节点不存在' in trace_text)
    check('name_month_not_exact_day_trace', '2023年9月更名通知名称与文号' in trace_text and '具体生效日仍未闭合' in trace_text)
    check('unexpected_fields_not_archived', '未转录、未归档' in trace_text and all(x in trace_text for x in ['原始网页', 'PDF', '图片', '响应字段', '无分类价值字段均未归档']))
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
        'modified_sources_checked': [s['source_id'] for s in extract['modified_sources']],
        'new_sources_checked': [s['source_id'] for s in extract['new_sources']],
        'legacy_master_rows_checked': len(legacy_ids),
        'legacy_sources_checked': 75,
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
        'schema': 'fusion-device-verifier-run/v13',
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
        'schema': 'fusion-device-verifier-run/v13',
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
