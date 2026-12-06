"""Synthetic visible transcripts and quotas; never consume real model quota."""
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from chorotheia import core, monitor, source_rebind
from chorotheia.adapters import run_hook, hook_configs
from chorotheia.guard import Tree, SafetyError, Transaction, lock
from chorotheia.memory import restore
from chorotheia.quota import normalize, evaluate, read_native
from chorotheia.installation import install, upgrade_global
from chorotheia import hook_diagnostics


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='chorotheia-monitor-')
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / 'project'
        self.project.mkdir()
        subprocess.run(['git', 'init', '-q', str(self.project)], check=True)
        self.tree = Tree(self.project)
        self.home = Tree(self.root / 'private', create=True, private=True)
        self.codex = self.root / 'user/.codex'
        self.sessions = self.codex / 'sessions/2026/11/26'
        self.sessions.mkdir(parents=True)
        self.env = patch.dict(os.environ, CODEX_HOME=str(self.codex))
        self.env.start()
        core.initialize(self.tree, self.home)
        self.m = core.require(self.tree)[0]
        self.sid = '12345678-1234-1234-1234-123456789abc'
        self.path = self.sessions / ('rollout-test-' + self.sid + '.jsonl')
        self.write({'type': 'session_meta', 'payload': {'id': self.sid, 'cwd': str(self.project)}})

    def tearDown(self):
        self.env.stop()
        self.tree.close()
        self.home.close()
        self.temp.cleanup()

    def write(self, record):
        with self.path.open('a') as f:
            f.write(json.dumps(record, ensure_ascii=False) + '\n')

    def message(self, text='决定先支持 Codex，Copilot 延后。', role='user', **extra):
        self.write({'type': 'response_item', 'timestamp': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    'payload': {'type': 'message', 'id': 'message-' + str(self.path.stat().st_size), 'role': role,
                                'content': [{'type': 'input_text' if role == 'user' else 'output_text', 'text': text}], **extra}})

    def enable(self):
        monitor.configure(self.home, self.m, self.project, True)
        self.scan()

    def scan(self, **kw):
        return monitor.scan(self.home, self.m, self.project, self.sid, str(self.path), **kw)

    def report(self, details=False):
        return monitor.public(monitor.load(self.home, self.m), details)

    def cp(self, **kw):
        return core.checkpoint(self.tree, self.home, kw.pop('summary', 'Reviewed fixture progress'), **kw)

    def token(self):
        return self.report()['streams'][0]['review_token']

    def quota(self, used, reset=None):
        return normalize({'primary': {'used_percent': used, 'resets_at': reset or time.time() + 3600}}, source='synthetic fixture')

    def test_disabled_monitor_does_not_open_untrusted_transcript(self):
        before = self.home.snapshot()
        r = monitor.scan(self.home, self.m, self.project, self.sid, '/not/authorized')
        self.assertFalse(r['enabled'])
        self.assertEqual(before, self.home.snapshot())

    def device_mismatch(self):
        self.enable()
        self.message('决定 fixture one')
        self.message('决定 fixture two')
        self.scan()
        data = monitor.load(self.home, self.m)
        stream = next(iter(data['streams'].values()))
        stream['device'] += 1
        monitor.save(self.home, self.m, data, self.project)

    def test_source_device_rebind_preview_transaction_and_scan(self):
        self.device_mismatch()
        before = monitor.load(self.home, self.m)
        snapshot = self.home.snapshot()
        preview = source_rebind.rebind(self.tree, self.home, self.sid, dry_run=True)
        self.assertEqual(self.home.snapshot(), snapshot)
        self.assertEqual(preview['verified_messages'], 2)
        result = source_rebind.rebind(self.tree, self.home, self.sid, preview['preview_token'])
        self.assertTrue(result['changed'])
        self.assertTrue(self.home.exists('backups/transactions/' + result['transaction'] + '.json'))
        after = monitor.load(self.home, self.m)
        old = next(iter(before['streams'].values()))
        new = next(iter(after['streams'].values()))
        self.assertEqual({k:v for k,v in old.items() if k != 'device'}, {k:v for k,v in new.items() if k != 'device'})
        self.assertEqual(new['device'], self.path.stat().st_dev)
        self.message('决定 after migration')
        self.scan()
        self.assertEqual(self.report()['pending_messages'], 3)

    def test_source_device_rebind_rejects_stale_preview_and_changed_source(self):
        self.device_mismatch()
        preview = source_rebind.rebind(self.tree, self.home, self.sid, dry_run=True)
        monitor.configure(self.home, self.m, self.project, warning=75)
        before = self.home.snapshot()
        with self.assertRaises(SafetyError):
            source_rebind.rebind(self.tree, self.home, self.sid, preview['preview_token'])
        self.assertEqual(before, self.home.snapshot())
        self.path.write_bytes(self.path.read_bytes().replace(b'fixture one', b'fixture TWO'))
        with self.assertRaises(SafetyError):
            source_rebind.rebind(self.tree, self.home, self.sid, dry_run=True)

    def test_source_device_rebind_rolls_back_on_failure(self):
        self.device_mismatch()
        preview = source_rebind.rebind(self.tree, self.home, self.sid, dry_run=True)
        old = self.home.read(monitor.location(self.m))
        put = Transaction.put
        def fail_after_put(tx, *args, **kw):
            put(tx, *args, **kw)
            raise RuntimeError('injected failure')
        with patch.object(Transaction, 'put', fail_after_put):
            with self.assertRaises(RuntimeError):
                source_rebind.rebind(self.tree, self.home, self.sid, preview['preview_token'])
        self.assertEqual(old, self.home.read(monitor.location(self.m)))

    def test_source_rebind_cli_obeys_project_lock(self):
        self.device_mismatch()
        preview = source_rebind.rebind(self.tree, self.home, self.sid, dry_run=True)
        old = self.home.read(monitor.location(self.m))
        opts = ['--project', str(self.project), '--home', str(self.home.root), '--session-id', self.sid]
        with lock(self.home, self.project):
            result = subprocess.run([sys.executable, '-B', '-m', 'chorotheia', 'source-rebind', *opts,
                                     '--expected-preview', preview['preview_token']], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('writer holds', result.stderr)
        self.assertEqual(old, self.home.read(monitor.location(self.m)))

    def test_source_rebind_refuses_missing_evidence_and_missing_token(self):
        self.enable()
        data = monitor.load(self.home, self.m)
        next(iter(data['streams'].values())).pop('header_sha256')
        monitor.save(self.home, self.m, data, self.project)
        with self.assertRaises(SafetyError):
            source_rebind.rebind(self.tree, self.home, self.sid, dry_run=True)
        self.message('决定 fixture')
        self.scan()
        data = monitor.load(self.home, self.m)
        stream = next(iter(data['streams'].values()))
        stream['device'] += 1
        stream['gap'] = True
        monitor.save(self.home, self.m, data, self.project)
        with self.assertRaises(SafetyError):
            source_rebind.rebind(self.tree, self.home, self.sid, dry_run=True)
        stream['gap'] = False
        data = monitor.load(self.home, self.m)
        next(iter(data['streams'].values()))['gap'] = False
        monitor.save(self.home, self.m, data, self.project)
        with self.assertRaises(SafetyError):
            source_rebind.rebind(self.tree, self.home, self.sid)

    def test_zero_pending_rebind_requires_recorded_header_and_preserves_cursors(self):
        self.enable()
        data = monitor.load(self.home, self.m)
        stream = next(iter(data['streams'].values()))
        stream['device'] += 1
        before = dict(stream)
        monitor.save(self.home, self.m, data, self.project)
        preview = source_rebind.rebind(self.tree, self.home, self.sid, dry_run=True)
        self.assertEqual(preview['evidence_mode'], 'recorded-header-and-cursor')
        self.assertEqual(preview['verified_messages'], 0)
        result = source_rebind.rebind(self.tree, self.home, self.sid, preview['preview_token'])
        self.assertTrue(result['changed'])
        after = next(iter(monitor.load(self.home, self.m)['streams'].values()))
        self.assertEqual({k: v for k, v in before.items() if k != 'device'},
                         {k: v for k, v in after.items() if k != 'device'})
        self.assertTrue(self.home.exists('backups/transactions/' + result['transaction'] + '.json'))
        self.message('New discussion after migration')
        self.scan()
        self.assertEqual(self.report()['pending_messages'], 1)

    def test_zero_pending_rebind_rejects_changed_recorded_header(self):
        self.enable()
        data = monitor.load(self.home, self.m)
        stream = next(iter(data['streams'].values()))
        stream['device'] += 1
        stream['header_sha256'] = '0' * 64
        monitor.save(self.home, self.m, data, self.project)
        before = self.home.snapshot()
        with self.assertRaisesRegex(SafetyError, 'recorded source header changed'):
            source_rebind.rebind(self.tree, self.home, self.sid, dry_run=True)
        self.assertEqual(before, self.home.snapshot())

    def test_zero_pending_rebind_rejects_stale_preview_and_rolls_back(self):
        self.enable()
        data = monitor.load(self.home, self.m)
        next(iter(data['streams'].values()))['device'] += 1
        monitor.save(self.home, self.m, data, self.project)
        preview = source_rebind.rebind(self.tree, self.home, self.sid, dry_run=True)
        monitor.configure(self.home, self.m, self.project, warning=75)
        with self.assertRaisesRegex(SafetyError, 'stale'):
            source_rebind.rebind(self.tree, self.home, self.sid, preview['preview_token'])
        preview = source_rebind.rebind(self.tree, self.home, self.sid, dry_run=True)
        old = self.home.read(monitor.location(self.m))
        put = Transaction.put
        def fail(tx, *args, **kwargs):
            put(tx, *args, **kwargs)
            raise RuntimeError('fixture failure')
        with patch.object(Transaction, 'put', fail):
            with self.assertRaises(RuntimeError):
                source_rebind.rebind(self.tree, self.home, self.sid, preview['preview_token'])
        self.assertEqual(old, self.home.read(monitor.location(self.m)))

    def test_pending_replay_allows_append_without_acknowledging_new_message(self):
        self.enable()
        self.message('first visible decision')
        self.scan()
        original = monitor.visible
        appended = []
        def append_during_replay(record):
            result = original(record)
            if result and not appended:
                appended.append(True)
                self.message('second visible decision')
            return result
        with patch.object(monitor, 'visible', side_effect=append_during_replay):
            page = monitor.discussion_page(self.home, self.m, self.project, self.sid, 1)
        self.assertEqual(len(page['messages']), 1)
        self.cp(review_discussion=[page['review_token']])
        self.scan()
        self.assertEqual(self.report()['pending_messages'], 1)

    def test_pending_replay_rejects_rewrite_even_with_append(self):
        self.enable()
        self.message('first visible decision')
        self.scan()
        original = monitor.visible
        changed = []
        def rewrite_and_append(record):
            result = original(record)
            if result and not changed:
                changed.append(True)
                raw = self.path.read_bytes().replace(b'first visible decision', b'other visible decision')
                self.path.write_bytes(raw)
                self.message('later message')
            return result
        with patch.object(monitor, 'visible', side_effect=rewrite_and_append):
            with self.assertRaisesRegex(SafetyError, 'changed during review'):
                monitor.discussion_page(self.home, self.m, self.project, self.sid, 1)
        self.assertEqual(self.report()['pending_messages'], 1)

    def test_pending_replay_rejects_path_replacement(self):
        self.enable()
        self.message('visible decision')
        self.scan()
        original = monitor.visible
        changed = []
        def replace_path(record):
            result = original(record)
            if result and not changed:
                changed.append(True)
                raw = self.path.read_bytes()
                self.path.rename(self.path.with_suffix('.old'))
                self.path.write_bytes(raw)
            return result
        with patch.object(monitor, 'visible', side_effect=replace_path):
            with self.assertRaisesRegex(SafetyError, '(changed|replaced) during review'):
                monitor.discussion_page(self.home, self.m, self.project, self.sid, 1)

    def test_source_diagnostics_classify_without_leaking_exception(self):
        self.enable()
        self.assertEqual(self.report()['source_health'], 'observed')
        data = monitor.load(self.home, self.m)
        next(iter(data['streams'].values()))['device'] += 1
        monitor.save(self.home, self.m, data, self.project)
        with self.assertRaises(SafetyError) as caught:
            self.scan()
        report = monitor.source_failure(self.home, self.m, self.project, self.sid, caught.exception)
        self.assertEqual(report['source_health'], 'degraded')
        diagnostic = report['source_diagnostics'][0]
        self.assertEqual(diagnostic['error']['code'], 'device_changed')
        self.assertIsNotNone(diagnostic['last_success_at'])
        report = monitor.source_failure(self.home, self.m, self.project, self.sid, ValueError('sensitive fixture'))
        self.assertNotIn('sensitive fixture', json.dumps(report))
        self.assertEqual(report['source_diagnostics'][0]['error']['code'], 'unknown')
        before = self.home.snapshot()
        inspected = monitor.public(monitor.load(self.home, self.m), details=True, home=self.home)
        self.assertEqual(inspected['source_diagnostics'][0]['error']['code'], 'device_changed')
        self.assertEqual(before, self.home.snapshot())

    def test_hook_diagnostics_records_completion_and_snapshot_without_payload(self):
        payload = {'cwd': str(self.project), 'session_id': self.sid, 'secret': 'private-payload-marker'}
        run_hook(self.home, 'codex', 'Stop', payload)
        report = hook_diagnostics.read(self.home, self.m)
        event = next(iter(report['events'].values()))
        self.assertEqual(event['state'], 'completed')
        self.assertTrue(event['snapshot_written'])
        self.assertIn('not authenticated', event['origin'])
        self.assertNotIn('private-payload-marker', json.dumps(report))
        self.assertNotIn(self.sid, json.dumps(report))

    def test_diagnostic_failure_never_blocks_hook(self):
        original = self.home.write
        def fail_diagnostics(path, *args, **kwargs):
            if path.endswith('/hook-diagnostics.json'):
                raise OSError('fixture')
            return original(path, *args, **kwargs)
        with patch.object(self.home, 'write', side_effect=fail_diagnostics):
            self.assertEqual(run_hook(self.home, 'codex', 'Stop', {'cwd': str(self.project)}), {})

    def test_prospective_binding_does_not_claim_old_history_reviewed(self):
        self.message('旧的决定')
        self.enable()
        r = self.report()
        self.assertEqual(r['pending_messages'], 0)
        self.assertIsNone(r['streams'][0]['reviewed_cursor'])
        self.message()
        self.scan()
        self.assertEqual(self.report()['pending_messages'], 1)

    def test_visible_only_candidates_have_source_offsets_and_redaction(self):
        self.enable()
        self.message('PRIVATE-REASONING', role='assistant', channel='analysis')
        self.message('PRIVATE-COMMENTARY', role='assistant', phase='commentary')
        self.write({'type': 'response_item', 'payload': {'type': 'function_call', 'arguments': 'PRIVATE-TOOL-INPUT'}})
        self.message('决定采用本地方案。password=do-not-store')
        self.message('已完成接口设计。', role='assistant', phase='final_answer')
        self.scan()
        r = self.report(True)
        self.assertEqual(r['pending_messages'], 2)
        text = json.dumps(r)
        for secret in ('PRIVATE-REASONING', 'PRIVATE-COMMENTARY', 'PRIVATE-TOOL-INPUT', 'do-not-store'):
            self.assertNotIn(secret, text)
        candidate = r['streams'][0]['candidates'][0]
        self.assertLess(candidate['byte_start'], candidate['byte_end'])
        self.assertEqual(candidate['classification'], 'inferred; requires review')
        self.assertTrue(r['streams'][0]['source'].endswith('.jsonl'))

    def test_duplicate_events_do_not_duplicate_messages(self):
        self.enable()
        self.message()
        first = self.scan()
        token = self.token()
        self.assertEqual(self.scan()['pending_messages'], first['pending_messages'])
        self.assertEqual(self.token(), token)

    def test_checkpoint_without_review_keeps_discussion_pending(self):
        self.enable()
        self.message()
        self.scan()
        cp = self.cp()
        self.assertTrue(cp['checkpoint']['reviewed_at'])
        self.assertTrue(cp['checkpoint']['unsummarized_progress']['pending'])
        self.assertEqual(cp['freshness']['state'], 'needs_review')
        self.assertEqual(self.report()['pending_messages'], 1)

    def test_exact_review_token_clears_only_acknowledged_discussion(self):
        self.enable()
        self.message()
        self.scan()
        token = self.token()
        cp = self.cp(review_discussion=[token], decisions=['Confirmed fixture decision'])
        self.assertEqual(self.report()['pending_messages'], 0)
        self.assertEqual(cp['checkpoint']['discussion_review_tokens'], [token])
        self.assertEqual(cp['freshness']['state'], 'reviewed')
        self.message('下一步验证')
        self.scan()
        self.assertEqual(self.report()['pending_messages'], 1)

    def test_paged_discussion_review_preserves_unread_and_new_messages(self):
        self.enable()
        for i in range(53):
            self.message('决定阶段 ' + str(i))
        self.scan()
        page = monitor.discussion_page(self.home, self.m, self.project, self.sid, 20)
        self.assertEqual(len(page['messages']), 20)
        self.assertEqual(page['remaining_messages'], 33)
        self.cp(review_discussion=[page['review_token']])
        self.assertEqual(self.report()['pending_messages'], 33)
        self.message('决定新增')
        self.scan()
        with self.assertRaises(SafetyError):
            self.cp(review_discussion=[page['review_token']])
        page = monitor.discussion_page(self.home, self.m, self.project, self.sid, 100)
        self.assertEqual(len(page['messages']), 34)
        self.cp(review_discussion=[page['review_token']])
        self.assertEqual(self.report()['pending_messages'], 0)

    def test_paged_review_command_line(self):
        self.enable()
        self.message('决定 first')
        self.message('决定 second')
        self.scan()
        base = [sys.executable, '-B', '-m', 'chorotheia']
        opts = ['--project', str(self.project), '--home', str(self.home.root)]
        result = subprocess.run(base + ['monitor', '--session-id', self.sid, '--page-size', '1'] + opts,
                                capture_output=True, text=True, check=True)
        page = json.loads(result.stdout)
        self.assertEqual(page['remaining_messages'], 1)
        subprocess.run(base + ['checkpoint', '--summary', 'Reviewed first message', '--review-discussion',
                               page['review_token']] + opts, capture_output=True, text=True, check=True)
        self.assertEqual(self.report()['pending_messages'], 1)

    def test_segment_refuses_changed_source_without_mutating_review(self):
        self.enable()
        self.message('决定旧值')
        self.message('决定结尾')
        self.scan()
        page = monitor.discussion_page(self.home, self.m, self.project, self.sid, 1)
        self.path.write_bytes(self.path.read_bytes().replace('旧值'.encode(), '新值'.encode()))
        with self.assertRaises(SafetyError):
            self.cp(review_discussion=[page['review_token']])
        self.assertEqual(self.report()['pending_messages'], 2)

    def test_stale_review_token_cannot_acknowledge_new_messages(self):
        self.enable()
        self.message()
        self.scan()
        stale = self.token()
        self.message('决定改变范围')
        self.scan()
        before = self.home.snapshot()
        with self.assertRaises(SafetyError):
            self.cp(review_discussion=[stale])
        self.assertEqual(before, self.home.snapshot())

    def test_failure_snapshot_preserves_notes_and_marks_unsummarized_without_model(self):
        self.enable()
        before = self.cp(summary='Known notes', tests=['Previously observed test'])['checkpoint']
        self.message()
        payload = {'cwd': str(self.project), 'session_id': self.sid, 'transcript_path': str(self.path),
                   'status': 'failed', 'error': 'usage limit reached password=never-store-error'}
        native_popen = subprocess.Popen
        def only_git(args, *a, **kw):
            if args[0] != 'git':
                raise AssertionError('No model or RPC process allowed')
            return native_popen(args, *a, **kw)
        with patch('chorotheia.quota.subprocess.Popen', side_effect=only_git):
            run_hook(self.home, 'codex', 'PostModelRequest', payload)
        cp = json.loads(self.tree.read('.agent/CHECKPOINT.json'))
        for key in ('summary', 'tests', 'reviewed_at', 'covered_git'):
            self.assertEqual(cp[key], before[key])
        self.assertEqual(cp['unsummarized_progress']['label'], '尚未总结的进展')
        self.assertEqual(self.report()['model_failure']['reason'], 'quota_or_rate_limit')
        self.assertNotIn('never-store-error', json.dumps(monitor.load(self.home, self.m)))

    def test_exhausted_quota_before_request_snapshots_known_notes(self):
        self.enable()
        known = self.cp(summary='Known notes')['checkpoint']
        self.write({'type': 'event_msg', 'timestamp': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    'payload': {'type': 'token_count', 'rate_limits': {'primary': {'used_percent': 100}}}})
        out = run_hook(self.home, 'codex', 'PreModelRequest', {'cwd': str(self.project), 'session_id': self.sid,
                                                             'transcript_path': str(self.path)})
        self.assertEqual(out, {})
        cp = json.loads(self.tree.read('.agent/CHECKPOINT.json'))
        self.assertEqual(cp['summary'], known['summary'])
        self.assertEqual(cp['reviewed_at'], known['reviewed_at'])
        self.assertEqual(cp['unsummarized_progress']['label'], '尚未总结的进展')

    def test_failure_acknowledgement_requires_explicit_token(self):
        self.enable()
        monitor.model_outcome(self.home, self.m, self.project, {'status': 'failed', 'error': 'network failure'})
        monitor.model_outcome(self.home, self.m, self.project, {'status': 'completed'})
        self.assertTrue(self.report()['unsummarized_progress'])
        self.cp(review_discussion=[self.report()['failure_review_token']])
        self.assertFalse(self.report()['unsummarized_progress'])

    def test_failed_request_still_snapshots_when_transcript_is_unsafe(self):
        self.enable()
        old = self.cp(summary='Known notes')['checkpoint']
        run_hook(self.home, 'codex', 'PostModelRequest', {'cwd': str(self.project), 'session_id': self.sid,
                 'transcript_path': '/outside/forbidden.jsonl', 'status': 'failed', 'error': 'usage limit'})
        cp = json.loads(self.tree.read('.agent/CHECKPOINT.json'))
        self.assertEqual(cp['summary'], old['summary'])
        self.assertTrue(cp['unsummarized_progress']['pending'])
        self.assertTrue(self.report()['source_errors'])
        self.assertTrue(self.report()['model_failure'])

    def test_thresholds_both_windows_and_multiple_buckets(self):
        data = normalize({'rateLimitsByLimitId': {'a': {'primary': {'usedPercent': 20}, 'secondary': {'usedPercent': 81}},
                                               'b': {'primary': {'usedPercent': 96}}}})
        self.assertEqual(len(data['windows']), 3)
        self.assertEqual(evaluate(data)['state'], 'critical')
        self.assertEqual(evaluate(self.quota(80))['state'], 'warning')
        self.assertEqual(evaluate(self.quota(100))['state'], 'exhausted')
        self.assertEqual(evaluate(self.quota(95), warning=60, critical=98)['state'], 'warning')

    def test_stale_missing_reset_and_invalid_quota_are_unknown(self):
        data = self.quota(99)
        self.assertEqual(evaluate(data, clock=time.time() + 301)['state'], 'unknown')
        self.assertEqual(evaluate(self.quota(99, reset=time.time() - 1))['state'], 'unknown')
        self.assertEqual(evaluate(None)['state'], 'unknown')
        for percent in (-1, 101, True, float('nan')):
            with self.assertRaises(SafetyError):
                self.quota(percent)

    def test_quota_passive_observation_and_notice_deduplication(self):
        self.enable()
        self.write({'type': 'event_msg', 'timestamp': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    'payload': {'type': 'token_count', 'rate_limits': {'primary': {'used_percent': 82}}}})
        r = self.scan()
        self.assertEqual(r['quota']['state'], 'warning')
        first = monitor.take_notice(self.home, self.m, self.project, 'PostToolUse', r)
        self.assertIn('整理检查点', first)
        self.assertEqual(monitor.take_notice(self.home, self.m, self.project, 'PostToolUse', r), '')
        self.assertEqual(self.report()['pending_messages'], 0)

    def test_hook_additional_context_is_advisory_and_not_a_block(self):
        self.enable()
        self.message()
        out = run_hook(self.home, 'codex', 'PostToolUse', {'cwd': str(self.project), 'session_id': self.sid,
                                                         'transcript_path': str(self.path)})
        self.assertIn('尚未总结', out['hookSpecificOutput']['additionalContext'])
        self.assertNotIn('decision', out)
        self.assertNotIn('continue', out)

    def test_partial_record_is_not_consumed_until_newline(self):
        self.enable()
        start = self.path.stat().st_size
        line = json.dumps({'type': 'response_item', 'payload': {'type': 'message', 'role': 'user',
                           'content': [{'type': 'input_text', 'text': '下一步验证'}]}})
        with self.path.open('a') as f:
            f.write(line)
        self.scan()
        self.assertEqual(self.report()['streams'][0]['observed_cursor'], start)
        with self.path.open('a') as f:
            f.write('\n')
        self.scan()
        self.assertEqual(self.report()['pending_messages'], 1)

    def catch_up(self):
        for _ in range(40):
            report = self.scan()
            if not report['source_backlog']:
                return report
        self.fail('Bounded scans did not reach the end of the fixture')

    def quota_event(self, used):
        self.write({'type': 'event_msg', 'timestamp': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    'payload': {'type': 'token_count', 'rate_limits': {'primary': {'used_percent': used}}}})

    def test_large_tool_output_does_not_hide_quota_hook_reminders(self):
        self.enable()
        reviewed = self.cp(summary='Known reviewed notes')['checkpoint']
        for used, label in [(80, 'warning'), (95, 'critical')]:
            self.write({'type': 'response_item', 'payload': {'type': 'custom_tool_call_output',
                        'output': 'PRIVATE-TOOL-OUTPUT' * 70000}})
            self.quota_event(used)
            outputs = []
            for _ in range(4):
                outputs.append(run_hook(self.home, 'codex', 'PostToolUse',
                               {'cwd': str(self.project), 'session_id': self.sid, 'transcript_path': str(self.path)}))
                if not self.report()['source_backlog']:
                    break
            self.assertEqual(self.report()['quota']['state'], label)
            self.assertIn('Quota ' + label, json.dumps(outputs))
        data = monitor.load(self.home, self.m)
        self.assertNotIn('PRIVATE-TOOL-OUTPUT', json.dumps(data))
        self.assertEqual(self.report()['pending_messages'], 0)
        self.assertFalse(self.report()['source_gap'])
        self.assertEqual(json.loads(self.tree.read('.agent/CHECKPOINT.json')), reviewed)

    def test_large_visible_message_retains_offsets_and_needs_explicit_review(self):
        self.enable()
        start = self.path.stat().st_size
        self.message('x' * (monitor.SCAN_BYTES + 123) + '决定采用本地方案。')
        end = self.path.stat().st_size
        r = self.catch_up()
        c = self.report(True)['streams'][0]['candidates'][0]
        self.assertEqual((c['byte_start'], c['byte_end']), (start, end))
        self.assertEqual(r['pending_messages'], 1)
        self.assertLess(len(self.home.read(monitor.location(self.m))), 6000)
        self.assertEqual(self.scan()['pending_messages'], 1)
        self.cp(review_discussion=[self.token()])
        self.assertEqual(self.report()['pending_messages'], 0)

    def test_large_partial_record_waits_for_newline_without_duplicate_discussion(self):
        self.enable()
        start = self.path.stat().st_size
        raw = json.dumps({'type': 'response_item', 'payload': {'type': 'message', 'role': 'user',
                         'content': [{'type': 'input_text', 'text': '决定 ' + 'x' * (monitor.SCAN_BYTES + 20)}]}})
        with self.path.open('a') as f:
            f.write(raw)
        r = self.scan()
        self.assertEqual(r['streams'][0]['observed_cursor'], start)
        self.assertTrue(r['source_backlog'])
        self.assertFalse(r['source_gap'])
        with self.path.open('a') as f:
            f.write('\n')
        self.quota_event(96)
        r = self.catch_up()
        self.assertEqual(r['pending_messages'], 1)
        self.assertEqual(r['quota']['state'], 'critical')

    def test_over_cap_record_drains_with_explicit_gap_and_later_quota(self):
        self.enable()
        self.message('决定先保留这条讨论')
        self.scan()
        reviewed = self.report()['streams'][0]['reviewed_cursor']
        start = self.path.stat().st_size
        self.write({'type': 'response_item', 'payload': {'type': 'message', 'role': 'user',
                    'content': [{'type': 'input_text', 'text': 'UNPARSED-PRIVATE ' * 40000}]}})
        end = self.path.stat().st_size
        # A skipped record could be a turn_context: suppress attribution until
        # a parsed context arrives, but continue reading account-wide quotas.
        self.message('决定归属未知，不能导入')
        self.write({'type': 'turn_context', 'payload': {'cwd': str(self.project)}})
        self.message('下一步归属已知')
        self.quota_event(95)
        with patch.object(monitor, 'MAX_RECORD_BYTES', 128000), patch.object(monitor, 'SCAN_BYTES', 64000):
            r = self.catch_up()
        self.assertEqual(r['quota']['state'], 'critical')
        self.assertEqual(r['pending_messages'], 2)
        s = self.report(True)['streams'][0]
        self.assertEqual(s['oversized_records'], 1)
        self.assertFalse(s['discarding_record'])
        self.assertEqual(s['last_oversized_record'], {'byte_start': start, 'byte_end': end, 'complete': True})
        self.assertEqual(s['reviewed_cursor'], reviewed)
        self.assertNotIn('UNPARSED-PRIVATE', json.dumps(monitor.load(self.home, self.m)))
        with self.assertRaises(SafetyError):
            self.cp(review_discussion=[self.token()])

    def test_over_cap_partial_record_keeps_drain_state_until_terminated(self):
        self.enable()
        with self.path.open('ab') as f:
            f.write(b'x' * 300000)
        with patch.object(monitor, 'MAX_RECORD_BYTES', 128000), patch.object(monitor, 'SCAN_BYTES', 64000):
            for _ in range(5):
                self.scan()
            s = self.report(True)['streams'][0]
            self.assertTrue(s['discarding_record'])
            self.assertFalse(s['last_oversized_record']['complete'])
            self.assertTrue(s['backlog'])
            with self.path.open('ab') as f:
                f.write(b'\n')
            self.quota_event(80)
            r = self.catch_up()
        self.assertEqual(r['quota']['state'], 'warning')
        self.assertTrue(r['source_gap'])
        self.assertFalse(r['streams'][0]['discarding_record'])

    def test_over_cap_drain_still_refuses_cursor_anchor_rewrite(self):
        self.enable()
        with self.path.open('ab') as f:
            f.write(b'x' * 300000)
        with patch.object(monitor, 'MAX_RECORD_BYTES', 128000), patch.object(monitor, 'SCAN_BYTES', 64000):
            r = self.scan()
            cursor = r['streams'][0]['observed_cursor']
            before = self.home.read(monitor.location(self.m))
            with self.path.open('r+b') as f:
                f.seek(cursor - 1)
                f.write(b'y')
            with self.assertRaises(SafetyError):
                self.scan()
        self.assertEqual(before, self.home.read(monitor.location(self.m)))

    def test_malformed_long_record_does_not_hide_later_quota_or_import_unknown_context(self):
        self.enable()
        with self.path.open('ab') as f:
            f.write(b'x' * (monitor.SCAN_BYTES + 100) + b'\n')
        self.message('决定归属未知')
        self.quota_event(95)
        r = self.catch_up()
        self.assertTrue(r['source_gap'])
        self.assertEqual(r['quota']['state'], 'critical')
        self.assertEqual(r['pending_messages'], 0)

    def test_fixed_scan_resumes_old_error_without_resetting_review_or_failure(self):
        self.enable()
        self.message('决定已核对的旧讨论')
        self.scan()
        self.cp(review_discussion=[self.token()])
        reviewed = self.report()['streams'][0]['reviewed_cursor']
        self.write({'type': 'response_item', 'payload': {'type': 'custom_tool_call_output',
                    'output': 'x' * (monitor.SCAN_BYTES + 50000)}})
        self.message('决定尚未核对的新讨论')
        self.quota_event(95)
        monitor.source_failure(self.home, self.m, self.project, self.sid)
        monitor.model_outcome(self.home, self.m, self.project, {'status': 'failed', 'error': 'usage limit'})
        r = self.catch_up()
        self.assertFalse(r['source_errors'])
        self.assertFalse(r['source_gap'])
        self.assertEqual(r['pending_messages'], 1)
        self.assertEqual(r['streams'][0]['reviewed_cursor'], reviewed)
        self.assertEqual(r['model_failure']['reason'], 'quota_or_rate_limit')
        self.assertEqual(r['quota']['state'], 'critical')

    def test_truncation_and_anchor_rewrite_preserve_cursor(self):
        self.enable()
        self.message()
        self.scan()
        before = self.home.snapshot()
        self.path.write_text('{}\n')
        with self.assertRaises(SafetyError):
            self.scan()
        self.assertEqual(before, self.home.snapshot())

    def test_path_identity_symlink_and_hardlink_refused(self):
        self.enable()
        outside = self.root / self.path.name
        outside.write_text(self.path.read_text())
        with self.assertRaises(SafetyError):
            monitor.scan(self.home, self.m, self.project, self.sid, str(outside))
        self.path.unlink()
        self.path.symlink_to(outside)
        with self.assertRaises((SafetyError, OSError)):
            self.scan()
        self.path.unlink()
        os.link(outside, self.path)
        with self.assertRaises(SafetyError):
            self.scan()

    def test_malformed_source_remains_pending_and_cannot_be_acknowledged(self):
        self.enable()
        with self.path.open('a') as f:
            f.write('{broken}\n')
        self.message()
        self.scan()
        self.assertTrue(self.report()['source_gap'])
        with self.assertRaises(SafetyError):
            self.cp(review_discussion=[self.token()])

    def test_other_project_context_is_not_imported(self):
        self.enable()
        self.write({'type': 'turn_context', 'payload': {'cwd': str(self.root / 'other')}})
        self.message('其他项目决定')
        self.scan()
        self.assertEqual(self.report()['pending_messages'], 0)

    def test_acknowledgement_rolls_back_if_checkpoint_transaction_fails(self):
        self.enable()
        self.message()
        self.scan()
        before = self.home.read(monitor.location(self.m))
        original = Transaction.put
        def fail(tx, rel, *args, **kw):
            if rel == '.agent/CHECKPOINT.json':
                raise SafetyError('synthetic failure')
            return original(tx, rel, *args, **kw)
        with patch.object(Transaction, 'put', fail):
            with self.assertRaises(SafetyError):
                self.cp(review_discussion=[self.token()])
        self.assertEqual(before, self.home.read(monitor.location(self.m)))
        self.assertEqual(self.report()['pending_messages'], 1)

    def test_stale_private_state_write_preserves_external_change(self):
        self.enable()
        stale = monitor.load(self.home, self.m)
        path = self.home.root / monitor.location(self.m)
        changed = json.loads(path.read_text())
        changed['external_note'] = 'preserve this change'
        path.write_text(json.dumps(changed))
        before = path.read_bytes()
        with self.assertRaises(SafetyError):
            monitor.save(self.home, self.m, stale, self.project)
        self.assertEqual(path.read_bytes(), before)

    def test_private_candidates_never_enter_project_checkpoint(self):
        self.enable()
        self.message('决定采用 PRIVATE-DISCUSSION-CONTENT')
        self.scan()
        cp = self.cp()
        self.assertNotIn('PRIVATE-DISCUSSION-CONTENT', json.dumps(cp))
        self.assertIn('PRIVATE-DISCUSSION-CONTENT', json.dumps(self.report(True)))

    def test_explicit_quota_refresh_does_not_start_a_model(self):
        with patch('chorotheia.monitor.read_native', return_value=self.quota(88)) as read:
            r = monitor.refresh(self.home, self.m, self.project, '/absolute/codex')
        read.assert_called_once_with('/absolute/codex')
        self.assertEqual(r['quota']['state'], 'warning')

    def test_warning_and_pending_discussion_survive_restore_budget(self):
        self.enable()
        self.message()
        self.scan()
        with patch('chorotheia.monitor.read_native', return_value=self.quota(98)):
            monitor.refresh(self.home, self.m, self.project, '/absolute/codex')
        self.cp(summary='长历史。' * 100)
        m = core.require(self.tree)[0]
        r = restore(self.tree, m, 1500, self.report())
        self.assertIn('Attention', r['loaded_fields'])
        self.assertIn('Quota', r['loaded_fields'])
        self.assertIn('尚未总结', r['text'])
        self.assertLessEqual(r['utf8_bytes'], 1500)

    def test_cli_configuration_and_preview_zero_writes(self):
        base = [sys.executable, '-B', '-m', 'chorotheia', 'monitor', '--project', str(self.project),
                '--home', str(self.home.root)]
        before = self.home.snapshot()
        r = subprocess.run(base + ['--enable', '--quota-warning', '70', '--dry-run'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(before, self.home.snapshot())
        r = subprocess.run(base + ['--enable', '--quota-warning', '70'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)['settings']['warning_percent'], 70)
        with self.assertRaises(SafetyError):
            monitor.configure(self.home, self.m, self.project, warning=99, critical=90)
        invalid = subprocess.run(base + ['--quota-warning', '99', '--quota-critical', '90', '--dry-run'], capture_output=True)
        self.assertEqual(invalid.returncode, 2)

    def test_oversized_hook_event_is_diagnostic_not_blocking(self):
        self.enable()
        before, project = self.home.snapshot(), self.tree.snapshot()
        payload = {'cwd': str(self.project), 'session_id': self.sid, 'transcript_path': str(self.path),
                   'tool_input': {'content': 'unrelated tool payload ' * 10000}}
        result = subprocess.run([sys.executable, '-B', '-m', 'chorotheia', 'hook', '--agent', 'codex',
                                 '--event', 'PostToolUse', '--home', str(self.home.root)],
                                input=json.dumps(payload), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {})
        self.assertIn('observation skipped', result.stderr)
        self.assertNotIn('unrelated tool payload', result.stderr)
        self.assertEqual(before, self.home.snapshot())
        self.assertEqual(project, self.tree.snapshot())

    def test_busy_observation_hook_does_not_block_tools_or_write_state(self):
        self.enable()
        before = self.home.read(monitor.location(self.m))
        payload = {'cwd': str(self.project), 'session_id': self.sid, 'transcript_path': str(self.path)}
        with lock(self.home, self.project):
            result = subprocess.run([sys.executable, '-B', '-m', 'chorotheia', 'hook', '--agent', 'codex',
                                     '--event', 'PostToolUse', '--home', str(self.home.root)],
                                    input=json.dumps(payload), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {})
        self.assertIn('writer busy', result.stderr)
        self.assertEqual(before, self.home.read(monitor.location(self.m)))

    def old_install(self):
        target, user = self.root / 'installed', self.root / 'user'
        configs = hook_configs(target / 'bin/chorotheia')
        configs['codex']['hooks'] = {k: v for k, v in configs['codex']['hooks'].items()
                                    if k in {'SessionStart', 'PreCompact', 'PostCompact', 'Stop'}}
        with patch('chorotheia.installation.hook_configs', return_value=configs):
            install(Path(__file__).resolve().parents[1], target, user)
        return target, user, configs

    def test_maintenance_adds_events_without_touching_existing_definitions_or_trust(self):
        target, user, configs = self.old_install()
        trust = user / '.codex/config.toml'
        trust.write_text('# existing native trust must be preserved\n')
        r = upgrade_global(target, source=Path(__file__).resolve().parents[1])
        self.assertTrue(r['changed'])
        new = json.loads((user / '.codex/hooks.json').read_text())
        for event, definition in configs['codex']['hooks'].items():
            self.assertEqual(new['hooks'][event], definition)
        self.assertIn('PostModelRequest', new['hooks'])
        self.assertEqual(trust.read_text(), '# existing native trust must be preserved\n')
        self.assertFalse(upgrade_global(target, source=Path(__file__).resolve().parents[1])['changed'])

    def test_maintenance_preserves_modified_native_hooks(self):
        target, user, configs = self.old_install()
        path = user / '.codex/hooks.json'
        configs['custom-user-setting'] = 'keep'
        path.write_text(json.dumps(configs))
        before = path.read_bytes()
        r = upgrade_global(target, source=Path(__file__).resolve().parents[1])
        self.assertIn('.codex/hooks.json', r['preserved_modified_registrations'])
        self.assertEqual(before, path.read_bytes())

    def test_native_rpc_sends_only_initialize_and_rate_limit_read(self):
        binary = self.root / 'codex'
        log = self.root / 'rpc-methods.jsonl'
        script = ('#!' + sys.executable + '\nimport sys,json\n'
                  'for line in sys.stdin:\n'
                  ' r=json.loads(line)\n'
                  ' with open(' + repr(str(log)) + ',"a") as f:f.write(r["method"]+"\\n")\n'
                  ' if r.get("id")==1: print(json.dumps({"id":1,"result":{}}),flush=True)\n'
                  ' if r.get("id")==2: print(json.dumps({"id":2,"result":{"rateLimits":{"primary":{"usedPercent":83}}}}),flush=True)\n')
        binary.write_text(script)
        binary.chmod(0o700)
        r = read_native(binary)
        self.assertEqual(evaluate(r)['state'], 'warning')
        self.assertEqual(log.read_text().splitlines(), ['initialize', 'initialized', 'account/rateLimits/read'])

    def test_native_rpc_timeout_is_bounded_and_process_is_reaped(self):
        binary = self.root / 'codex'
        binary.write_text('#!' + sys.executable + '\nimport time\ntime.sleep(30)\n')
        binary.chmod(0o700)
        start = time.monotonic()
        with self.assertRaises(SafetyError):
            read_native(binary, timeout=0.05)
        self.assertLess(time.monotonic() - start, 3)


if __name__ == '__main__':
    unittest.main()
