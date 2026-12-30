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

VERSION = 'v15'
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


def git(*args, text=True):
    return subprocess.run(
        ['git', '-c', 'core.quotepath=false', '-C', str(ROOT), *args],
        check=True, capture_output=True, text=text, encoding='utf-8' if text else None,
    ).stdout


def git_blob(path):
    return git('hash-object', str(path)).strip()


def git_show(path):
    return git('show', f'{CRITERIA["iteration_commit"]}:{path}')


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


def without_date_metadata(body):
    prefixes = ('- 页面日期：', '- 日期口径：', '- 访问方式：')
    return '\n'.join(line for line in body.splitlines() if not line.startswith(prefixes)).rstrip('\n')


def execute():
    required = [
        'README.md', 'ledger/device-institute-index.md', 'ledger/confusion-register.md',
        'verifier/README.md', 'verifier/v15/criteria.json', 'verifier/v15/verify.py',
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

    spec_keys = [
        'evidence_extract', 'build_script', 'build_result',
        'timestamp_correction_script', 'timestamp_correction_audit',
        'original_extract_pretimestamp_correction', 'original_build_result_pretimestamp_correction',
        'claims_register', 'register_script', 'evidence_register_result',
    ]
    for key in spec_keys:
        spec = CRITERIA[key]
        path = Path(spec['path'])
        exists = path.is_file()
        check(f'{key}_exists', exists)
        actual = sha256(path) if exists else 'missing'
        check(f'{key}_sha256', exists and actual == spec['sha256'], actual)

    extract_path = Path(CRITERIA['evidence_extract']['path'])
    extract = json.loads(extract_path.read_text(encoding='utf-8'))
    build_result = json.loads(Path(CRITERIA['build_result']['path']).read_text(encoding='utf-8'))
    correction = json.loads(Path(CRITERIA['timestamp_correction_audit']['path']).read_text(encoding='utf-8'))
    original_extract = json.loads(Path(CRITERIA['original_extract_pretimestamp_correction']['path']).read_text(encoding='utf-8'))
    expected_counts = {
        'master_records': EXPECTED['master_records'],
        'institution_subjects': EXPECTED['institution_subjects'],
        'source_sections': EXPECTED['source_sections'],
        **EXPECTED['status_counts'],
    }

    check('iteration_base_tree_recomputed', git('rev-parse', f'{CRITERIA["iteration_commit"]}^{{tree}}').strip() == CRITERIA['base_tree'])
    check('remote_base_tree_recomputed', git('rev-parse', f'{CRITERIA["remote_base_head"]}^{{tree}}').strip() == CRITERIA['base_tree'])
    local_base = subprocess.run(['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', CRITERIA['iteration_commit'], 'HEAD'], capture_output=True)
    check('iteration_base_is_local_ancestor', local_base.returncode == 0, local_base.returncode)
    remote_base = subprocess.run(['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', CRITERIA['remote_base_head'], 'origin/main'], capture_output=True)
    check('remote_base_is_origin_ancestor', remote_base.returncode == 0, remote_base.returncode)

    check('build_result_status', build_result.get('status') == 'built', build_result.get('status'))
    check('build_result_records', build_result.get('records') == ['D-024'], build_result.get('records'))
    check('build_result_decision', build_result.get('decision') == 'existing_record_publication_date_metadata_extension_operating_unchanged')
    check('build_result_new_records_created', build_result.get('new_records_created') is False)
    check('build_result_base', build_result.get('base_head') == CRITERIA['iteration_commit'])
    check('build_result_tree', build_result.get('base_tree') == CRITERIA['base_tree'])
    check('build_result_remote_base', build_result.get('remote_base_head') == CRITERIA['remote_base_head'])
    check('build_result_counts', build_result.get('counts') == expected_counts, build_result.get('counts'))
    check('build_result_modified_sources', build_result.get('modified_sources') == ['S69', 'S72', 'S76'])
    check('build_result_new_sources', build_result.get('new_sources') == ['S82'])
    check('build_result_unchanged_old_sources', build_result.get('unchanged_old_source_count') == 78)
    check('build_result_confusion_appended', build_result.get('confusion_appended') == 'C-028')
    check('build_result_extract_binding', build_result.get('extract_sha256') == CRITERIA['evidence_extract']['sha256'])
    check('build_result_claims_binding', build_result.get('claims_sha256') == CRITERIA['claims_register']['sha256'])
    check('build_result_fact_hashes', build_result.get('files_sha256') == {rel: EXPECTED['sha256'][rel] for rel in ['README.md', 'ledger/confusion-register.md', 'ledger/device-institute-index.md']})
    privacy_expected = {
        'selection_only': True,
        'raw_html_archived': False,
        'raw_images_archived': False,
        'response_headers_archived': False,
        'response_cookies_archived': False,
        'personal_or_contact_fields_retained': False,
        'unexpected_fields_retained': False,
    }
    check('build_result_privacy', build_result.get('privacy') == privacy_expected, build_result.get('privacy'))

    corrected_at = datetime.fromisoformat(correction['corrected_at'])
    extract_created_at = datetime.fromisoformat(extract['created_at'])
    build_timestamp = datetime.fromisoformat(build_result['timestamp'])
    check('timestamp_correction_status', correction.get('status') == 'PASS')
    check('timestamp_correction_old_value', original_extract['created_at'] == '2026-12-30T15:46:00+08:00')
    check('timestamp_correction_new_value', extract['created_at'] == correction['measured_extract_mtime'] == '2026-12-30T15:42:44+08:00')
    check('timestamp_correction_ordering', extract_created_at < build_timestamp < corrected_at)
    check('timestamp_correction_old_hash', correction['extract']['old_sha256'] == '76b1fa4097c6baf5b6abb9682e032050eb32898544ec9cb8e34918271aa995c2')
    check('timestamp_correction_new_hash', correction['extract']['new_sha256'] == CRITERIA['evidence_extract']['sha256'])
    check('timestamp_correction_original_extract_copy', correction['extract']['original_copy_sha256'] == CRITERIA['original_extract_pretimestamp_correction']['sha256'])
    check('timestamp_correction_original_build_copy', correction['build_result']['original_copy_sha256'] == CRITERIA['original_build_result_pretimestamp_correction']['sha256'])
    check('timestamp_correction_build_hash_cascaded', correction['build_result']['new_sha256'] == CRITERIA['build_result']['sha256'] and correction['build_result']['extract_sha256_cascaded'] is True)
    check('timestamp_correction_fact_files_unchanged', correction['fact_files_sha256_unchanged'] == build_result['files_sha256'])
    correction_link = build_result.get('timestamp_correction', {})
    check('build_result_correction_link', correction_link.get('audit_path') == CRITERIA['timestamp_correction_audit']['path'] and correction_link.get('corrected_extract_sha256') == CRITERIA['evidence_extract']['sha256'])
    check('timestamp_correction_no_publish_claim', correction.get('repository_or_remote_publish_performed') is False)

    decision = extract['decision']
    check('extract_base_commit', extract['base_head'] == CRITERIA['iteration_commit'])
    check('extract_base_tree', extract['base_tree'] == CRITERIA['base_tree'])
    check('extract_remote_base_commit', extract['remote_base_head'] == CRITERIA['remote_base_head'])
    check('extract_retrieved_on', extract.get('retrieved_on') == '2026-12-30')
    check('extract_decision_records', decision.get('record_ids') == ['D-024'])
    check('extract_decision_action', decision.get('action') == 'existing_record_publication_date_metadata_extension_operating_unchanged' and decision.get('new_records_created') is False)
    check('extract_source_counts', decision.get('sources_before') == 81 and decision.get('sources_after') == 82)
    check('extract_modified_sources', decision.get('modified_sources') == ['S69', 'S72', 'S76'])
    check('extract_new_sources', decision.get('new_sources') == ['S82'])
    check('extract_master_roster_link', decision.get('master_roster_link') is None)
    check('extract_privacy_whitelist', extract.get('privacy') == privacy_expected, extract.get('privacy'))
    check('extract_pending_fields', extract.get('remaining_pending') == [
        'HHMAX-901配套系统升级完成边界。',
        '最新FRC形成实验周期与实测参数。',
        '整机FRC实验重复运行记录。',
        '独立论文或第三方实验复现。',
    ], extract.get('remaining_pending'))
    boundaries = '\n'.join(extract.get('unchanged_technical_boundaries', []))
    check('extract_technical_boundaries', all(x in boundaries for x in ['D-024继续保持operating', '不创建D-026', '超过500次', '不等于整机FRC形成实验', '不升级为独立论文或第三方复现', '不连接硕士入口', '085800能源动力专业学位硕士']))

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
    check('retrieval_dates_present', '证据清单（S01～S38检索日期为2026-12-29；S39～S82检索日期为2026-12-30）' in index)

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

    for i in range(1, 29):
        check(f'confusion_C_{i:03d}_once', confusion.count(f'## C-{i:03d} ') == 1)
    check('confusion_C_029_absent', '## C-029 ' not in confusion)
    for i in range(1, 5):
        check(f'confusion_E_{i:03d}_present', f'E-{i:03d}（2026-12-' in confusion)
    check('e003_limited_not_reversed', '本勘误只纠正地域泛化，**不推翻**C-001关于星火一号项目时间线的核心结论' in confusion)
    baseline_confusion = git_show('ledger/confusion-register.md')
    check('confusion_legacy_byte_prefix_unchanged', confusion.startswith(baseline_confusion))
    appended_confusion = confusion[len(baseline_confusion):] if confusion.startswith(baseline_confusion) else ''
    check('confusion_only_hhmax_s69_s72_dates_appended', appended_confusion.lstrip('\n').startswith('## HHMAX-901 S69／S72页面日期续核追加（2026-12-30）') and appended_confusion.count('## C-028 ') == 1)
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
    check('baseline_prior_run_count_33', len(baseline_run_lines) == 33, len(baseline_run_lines))

    baseline_index = git_show('ledger/device-institute-index.md')
    baseline_rows = {row.split('|')[1].strip(): row for row in rows_of(baseline_index)}
    current_rows = {row.split('|')[1].strip(): row for row in rows}
    check('baseline_master_row_count_25', len(baseline_rows) == 25, len(baseline_rows))
    legacy_ids = [f'D-{i:03d}' for i in range(1, 26) if i != 24]
    for record_id in legacy_ids:
        check(f'legacy_master_row_unchanged:{record_id}', current_rows.get(record_id) == baseline_rows.get(record_id))
    _, baseline_source_map = sources_of(baseline_index)
    check('baseline_source_count_81', len(baseline_source_map) == 81, len(baseline_source_map))
    legacy_source_ids = [f'S{i:02d}' for i in range(1, 82) if i not in {69, 72, 76}]
    check('legacy_source_ids_78', len(legacy_source_ids) == 78, len(legacy_source_ids))
    for source_id in legacy_source_ids:
        current = source_map.get(source_id)
        baseline = baseline_source_map.get(source_id)
        unchanged = current is not None and baseline is not None and current['publisher'] == baseline['publisher'] and current['body'].rstrip('\n') == baseline['body'].rstrip('\n')
        check(f'legacy_source_unchanged:{source_id}', unchanged)

    matching = [row for row in rows if row.startswith('| D-024 |')]
    check('d024_exactly_once', len(matching) == 1, len(matching))
    if len(matching) == 1:
        cells = [cell.strip() for cell in matching[0].strip().strip('|').split('|')]
        baseline_cells = [cell.strip() for cell in baseline_rows['D-024'].strip().strip('|').split('|')]
        check('d024_cell_count', len(cells) == 7, len(cells))
        if len(cells) == 7:
            check('d024_id_name_frozen', cells[0] == 'D-024' and cells[1] == baseline_cells[1] == 'HHMAX-901')
            check('d024_institution_type_frozen', cells[2] == baseline_cells[2] and cells[3] == baseline_cells[3])
            check('d024_operating_status_text_frozen', cells[4] == baseline_cells[4] and cells[4].startswith('**已建成／有运行证据**'))
            check('d024_confidence_prefix_frozen', cells[6].rsplit('；', 1)[0] == baseline_cells[6].rsplit('；', 1)[0])
            check('d024_sources_exact', cells[6].endswith('S51／S52／S53／S54／S55／S69／S70／S71／S72／S76／S82'), cells[6])
            check('d024_no_roster_link', '硕士' not in matching[0] and decision.get('master_roster_link') is None)
            check('d024_dates_closed_without_status_change', all(x in cells[5] for x in ['S69～S71页面日期已分别由官网新闻列表闭合为2026-11-27、2026-11-25、2026-10-13', 'S72页面日期已由官网新闻列表第6页闭合为2025-08-27', '日期闭合不改变技术状态']))
            check('d024_pending_technical_fields_preserved', all(x in cells[5] for x in ['配套系统升级完成边界', '最新FRC实验周期', '整机重复运行与独立复现待核']))
    check('d021_d025_frozen', current_rows.get('D-021') == baseline_rows.get('D-021') and current_rows.get('D-025') == baseline_rows.get('D-025'))
    check('d002_hl3_row_frozen', current_rows.get('D-002') == baseline_rows.get('D-002'))
    check('d024_queue_resolution', all(x in index for x in ['S69～S71日期已闭合为2026-11-27、2026-11-25、2026-10-13', 'S72日期已由官网第6页列表闭合为2025-08-27', 'S69～S72日期已闭合，独立复现未闭合']))
    check('hl2m_remains_alias_not_new_device', 'HL-2M已归并D-002' in index and '中国环流三号（HL-3；原名中国环流器二号M／HL-2M）' in index)
    check('roster_verifier_explicitly_isolated', '装置与招生入口只有在同一官方证据链闭合时才连接' in index and '不生成“择校v7通过”结论' in index)
    check('energy_power_professional_degree_excluded', '当前择校范围继续排除085800能源动力专业学位硕士' in index)

    expected_dates = {'S69': '2026-11-27', 'S72': '2025-08-27'}
    for sid, published_on in expected_dates.items():
        current = source_map.get(sid)
        baseline = baseline_source_map.get(sid)
        check(f'{sid}_section_present', current is not None and baseline is not None)
        if current is None or baseline is None:
            continue
        check(f'{sid}_publisher_url_frozen', current['publisher'] == baseline['publisher'] and re.findall(r'^- URL：(.*)$', current['body'], flags=re.M) == re.findall(r'^- URL：(.*)$', baseline['body'], flags=re.M))
        check(f'{sid}_only_date_metadata_changed', without_date_metadata(current['body']) == without_date_metadata(baseline['body']))
        check(f'{sid}_publication_date_exact', f'- 页面日期：{published_on}；' in current['body'])
        check(f'{sid}_official_list_access_closed', f'publication_date_closed_by_official_news_index_{"S76" if sid == "S69" else "S82"}' in current['body'])
        check(f'{sid}_pending_date_removed', '- 页面日期：页面日期待核' not in current['body'])
    check('s69_adjacent_date_rejected', '2026.11.25' not in source_map['S69']['body'] and '- 页面日期：2026-11-27；' in source_map['S69']['body'])
    check('s70_s71_full_blocks_frozen', source_map['S70']['body'].rstrip('\n') == baseline_source_map['S70']['body'].rstrip('\n') and source_map['S71']['body'].rstrip('\n') == baseline_source_map['S71']['body'].rstrip('\n'))
    check('s70_s71_dates_frozen', '- 页面日期：2026-11-25；' in source_map['S70']['body'] and '- 页面日期：2026-10-13；' in source_map['S71']['body'])
    check('s72_event_and_material_dates_separate', all(x in source_map['S72']['body'] for x in ['8月22日至25日会议时间', '2025-08-25演示材料时间', '均不等于发布日期']))

    s76 = source_map.get('S76')
    check('s76_section_present', s76 is not None)
    if s76 is not None:
        check('s76_three_title_date_mappings', all(x in s76['body'] for x in ['2026.11.27', '2026.11.25', '2026.10.13', '197页（S69）', '196页（S70）', '192页（S71）']))
        check('s76_only_s69_mapping_expanded', 'publication_date_closed_for_S69' in s76['body'] and '不闭合S72页面发布日期' in s76['body'])
        check('s76_no_new_experiment', '不证明新的实验' in s76['body'] and '独立复现' in s76['body'])
    s82 = source_map.get('S82')
    check('s82_section_present', s82 is not None and 'S82' not in baseline_source_map)
    if s82 is not None:
        check('s82_url_exact', '- URL：https://www.hhmax-energy.com/xinwendongtai?orderway=desc&page=6' in s82['body'])
        check('s82_title_date_mapping', all(x in s82['body'] for x in ['2025.08.27', '136页（S72）', '公司动态｜瀚海聚能参加第二十二届全国等离子体科学技术会议']))
        check('s72_publication_closed_by_s82', 'publication_date_closed_for_S72' in s82['body'])
        check('s82_event_material_not_publication', all(x in s82['body'] for x in ['8月22日至25日会议时间', '2025-08-25演示材料时间', '不移植为详情页发布日期']))
        check('s82_no_new_experiment_or_independent_reproduction', all(x in s82['body'] for x in ['不证明新的实验', '独立论文', '第三方复现', '整机FRC形成']))

    evidence = {item['source_id']: item for item in extract.get('evidence', [])}
    check('extract_evidence_source_ids', list(evidence) == ['S76', 'S82'], list(evidence))
    if list(evidence) == ['S76', 'S82']:
        check('s76_extract_http_and_mapping', evidence['S76']['http_status'] == 200 and evidence['S76']['response_bytes'] == 33862 and evidence['S76']['title_date_mapping']['date'] == '2026-11-27' and evidence['S76']['title_date_mapping']['detail_source_id'] == 'S69')
        check('s76_extract_existing_mappings', evidence['S76']['existing_mappings_retained'] == {'S70': '2026-11-25', 'S71': '2026-10-13'})
        check('s82_extract_http_and_mapping', evidence['S82']['http_status'] == 200 and evidence['S82']['response_bytes'] == 33919 and evidence['S82']['title_date_mapping']['date'] == '2025-08-27' and evidence['S82']['title_date_mapping']['detail_source_id'] == 'S72')
        check('extract_negative_search_boundary', '检索未返回发布日期时不据此推断页面不存在' in extract['negative_search_boundary'])

    register_result = json.loads(Path(CRITERIA['evidence_register_result']['path']).read_text(encoding='utf-8'))
    check('evidence_register_data_cutoff', register_result.get('data_cutoff') == '2026-12-30')
    check('evidence_register_errors_empty', register_result['errors'] == [] and register_result['stats']['error_count'] == 0, register_result['errors'])
    check('evidence_register_eight_medium', register_result['stats']['total'] == 8 and register_result['stats']['by_confidence']['Medium'] == 8, register_result['stats'])
    check('evidence_register_public_urls', register_result['stats']['no_public_url'] == 0)

    for rel, expected in EXPECTED['old_git_blobs'].items():
        actual = git_blob(ROOT / rel)
        check(f'old_blob:{rel}', actual == expected, actual)
    for rel, expected in EXPECTED['roster_sha256'].items():
        actual = sha256(ROSTER / rel)
        check(f'roster_baseline:{rel}', actual == expected, actual)
    for rel, expected in EXPECTED['prior_verifier_sha256'].items():
        actual = sha256(ROOT / rel)
        check(f'prior_verifier_unchanged:{rel}', actual == expected, actual)
    check('prior_verifier_files_28', len(EXPECTED['prior_verifier_sha256']) == 28, len(EXPECTED['prior_verifier_sha256']))
    for rel, expected in EXPECTED['prior_run_sha256'].items():
        actual = sha256(ROOT / rel)
        check(f'prior_run_unchanged:{rel}', actual == expected, actual)
    check('prior_run_files_33', len(EXPECTED['prior_run_sha256']) == 33, len(EXPECTED['prior_run_sha256']))

    relative_links = re.findall(r'\]\(([^)]+)\)', index)
    local_links = [x for x in relative_links if not urlparse(x).scheme]
    check('internal_links_exist', all((ROOT / 'ledger' / link).is_file() for link in local_links), local_links)
    check('spark_is_link_not_duplicate', index.count('](spark-one-xinghuo.md)') == 1 and not any('星火一号' in row.split('|')[2] for row in rows))
    privacy_corpus = '\n'.join([
        index, confusion, readme, extract_path.read_text(encoding='utf-8'),
        Path(CRITERIA['claims_register']['path']).read_text(encoding='utf-8'),
        Path(CRITERIA['evidence_register_result']['path']).read_text(encoding='utf-8'),
        Path(CRITERIA['build_result']['path']).read_text(encoding='utf-8'),
        Path(CRITERIA['timestamp_correction_audit']['path']).read_text(encoding='utf-8'),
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
        'repository_head': git('rev-parse', 'HEAD').strip(),
        'origin_main': git('rev-parse', 'origin/main').strip(),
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
        'modified_sources_checked': decision['modified_sources'],
        'new_sources_checked': decision['new_sources'],
        'legacy_master_rows_checked': len(legacy_ids),
        'legacy_sources_checked': len(legacy_source_ids),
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
        'schema': 'fusion-device-verifier-run/v15',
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
        'schema': 'fusion-device-verifier-run/v15',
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
