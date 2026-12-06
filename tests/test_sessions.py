"""Private session routing, prospective scope and safe lifecycle integration."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
try:
    from . import test_monitor as fixtures
except ImportError:
    import test_monitor as fixtures
from chorotheia import core, monitor, sessions, source_rebind, gap_reconcile
from chorotheia.adapters import run_hook
from chorotheia.guard import Tree, SafetyError, Transaction, lock


class SessionTests(unittest.TestCase):
    setUp = fixtures.MonitorTests.setUp
    tearDown = fixtures.MonitorTests.tearDown
    write = fixtures.MonitorTests.write
    message = fixtures.MonitorTests.message
    scan = fixtures.MonitorTests.scan
    report = fixtures.MonitorTests.report
    cp = fixtures.MonitorTests.cp
    token = fixtures.MonitorTests.token
    catch_up = fixtures.MonitorTests.catch_up
    quota_event = fixtures.MonitorTests.quota_event

    def parent_session(self):
        self.path.write_text(json.dumps({'type': 'session_meta', 'payload':
                                        {'id': self.sid, 'cwd': str(self.root)}}) + '\n')

    def bind(self, **extra):
        return sessions.bind(self.home, self.project, self.sid, str(self.path), **extra)

    def payload(self, **extra):
        return dict(cwd=str(self.root), session_id=self.sid, transcript_path=str(self.path), **extra)

    def second_project(self):
        p = self.root/'other'
        p.mkdir()
        with Tree(p) as t:
            core.initialize(t, self.home)
        return p

    def test_preview_zero_writes_and_repeated_bind_keeps_boundary(self):
        self.parent_session()
        before = self.tree.snapshot(), self.home.snapshot()
        preview = self.bind(enable_monitor=True, dry_run=True)
        self.assertTrue(preview['would_bind'])
        self.assertEqual(before, (self.tree.snapshot(), self.home.snapshot()))
        first = self.bind(enable_monitor=True)
        self.message('决定下一步验证')
        before = self.tree.snapshot(), self.home.snapshot()
        second = self.bind(enable_monitor=True)
        self.assertFalse(second['changed'])
        self.assertEqual(first['binding']['start_cursor'], second['binding']['start_cursor'])
        self.assertEqual(before, (self.tree.snapshot(), self.home.snapshot()))

    def test_parent_prompt_restores_child_and_stop_checkpoints_only_child(self):
        self.parent_session()
        self.bind()
        before = self.tree.snapshot()
        out = run_hook(self.home, 'codex', 'UserPromptSubmit', self.payload())
        text = out['hookSpecificOutput']['additionalContext']
        self.assertIn(str(self.project), text)
        self.assertIn('SOURCE .agent/CHECKPOINT.json', text)
        self.assertLessEqual(len(text.encode()), 2400)
        self.assertEqual(before, self.tree.snapshot())
        run_hook(self.home, 'codex', 'Stop', self.payload())
        cp = json.loads(self.tree.read('.agent/CHECKPOINT.json'))
        self.assertEqual(cp['agent'], 'codex:Stop')
        self.assertFalse((self.root/'.agent').exists())

    def test_binding_is_prospective_and_filters_sibling_context(self):
        self.parent_session()
        self.message('决定 PRIVATE-OLD-DISCUSSION')
        binding = self.bind(enable_monitor=True)['binding']
        self.message('决定绑定后的本项目讨论')
        self.write({'type': 'turn_context', 'payload': {'cwd': str(self.root/'sibling')}})
        self.message('决定 PRIVATE-SIBLING-DISCUSSION')
        self.write({'type': 'turn_context', 'payload': {'cwd': str(self.project/'..'/'sibling')}})
        self.message('决定 PRIVATE-DOTDOT-SIBLING')
        self.write({'type': 'turn_context', 'payload': {'cwd': str(self.project)}})
        self.message('下一步从项目目录验证')
        r = self.scan()
        self.assertEqual(r['pending_messages'], 2)
        self.assertEqual(r['streams'][0]['baseline_cursor'], binding['start_cursor'])
        text = json.dumps(monitor.load(self.home, self.m))
        self.assertNotIn('PRIVATE-OLD-DISCUSSION', text)
        self.assertNotIn('PRIVATE-SIBLING-DISCUSSION', text)
        self.assertNotIn('PRIVATE-DOTDOT-SIBLING', text)
        with self.assertRaises(SafetyError):
            self.scan(include_existing=True)

    def test_segment_review_preserves_binding_scope_and_unread_messages(self):
        self.parent_session()
        self.bind(enable_monitor=True)
        self.message('决定 first')
        self.write({'type': 'turn_context', 'payload': {'cwd': str(self.root/'sibling')}})
        self.message('决定 PRIVATE-SIBLING')
        self.write({'type': 'turn_context', 'payload': {'cwd': str(self.project)}})
        self.message('决定 second')
        self.scan()
        page = monitor.discussion_page(self.home, self.m, self.project, self.sid, 1)
        self.assertNotIn('PRIVATE-SIBLING', json.dumps(page))
        self.cp(review_discussion=[page['review_token']])
        self.assertEqual(self.report()['pending_messages'], 1)
        page = monitor.discussion_page(self.home, self.m, self.project, self.sid, 10)
        self.assertIn('second', json.dumps(page))

    def test_device_rebind_updates_bound_session_and_monitor_together(self):
        self.parent_session()
        self.bind(enable_monitor=True)
        self.message('决定 scoped message')
        self.scan()
        data = monitor.load(self.home, self.m)
        stream = next(iter(data['streams'].values()))
        stream['device'] += 1
        monitor.save(self.home, self.m, data, self.project)
        binding, oldhash = sessions.read(self.home, self.sid)
        binding['source']['device'] += 1
        from chorotheia.guard import encode
        self.home.write(sessions.location(self.sid), encode(binding), oldhash)
        preview = source_rebind.rebind(self.tree, self.home, self.sid, dry_run=True)
        self.assertTrue(preview['binding_included'])
        old_monitor = self.home.read(monitor.location(self.m))
        old_binding = self.home.read(sessions.location(self.sid))
        put = Transaction.put
        def fail_binding(tx, rel, *args, **kwargs):
            if rel == sessions.location(self.sid):
                raise RuntimeError('injected second write failure')
            return put(tx, rel, *args, **kwargs)
        with patch.object(Transaction, 'put', fail_binding):
            with self.assertRaises(RuntimeError):
                source_rebind.rebind(self.tree, self.home, self.sid, preview['preview_token'])
        self.assertEqual(self.home.read(monitor.location(self.m)), old_monitor)
        self.assertEqual(self.home.read(sessions.location(self.sid)), old_binding)
        result = source_rebind.rebind(self.tree, self.home, self.sid, preview['preview_token'])
        self.assertTrue(result['changed'])
        self.assertTrue(sessions.status(self.home, self.sid)['valid'])
        self.assertEqual(self.report()['pending_messages'], 1)

    def gap_fixture(self, record_type='compacted', unknown_visible=False):
        self.parent_session()
        self.bind(enable_monitor=True)
        self.message('决定 first')
        self.write({'type': record_type, 'payload': {'replacement_history': [], 'padding': 'x' * 2048}})
        if unknown_visible:
            self.message('决定 source context unknown')
        self.write({'type': 'turn_context', 'payload': {'cwd': str(self.project)}})
        self.message('决定 second')
        self.scan()
        data = monitor.load(self.home, self.m)
        stream = next(iter(data['streams'].values()))
        self.assertTrue(stream['gap'])
        stream['device'] += 1
        monitor.save(self.home, self.m, data, self.project)
        binding, oldhash = sessions.read(self.home, self.sid)
        binding['source']['device'] += 1
        from chorotheia.guard import encode
        self.home.write(sessions.location(self.sid), encode(binding), oldhash)

    def test_gap_reconciliation_and_paged_review(self):
        with patch.object(monitor, 'MAX_RECORD_BYTES', 1024):
            self.gap_fixture()
            before = self.home.snapshot()
            preview = gap_reconcile.reconcile(self.tree, self.home, self.sid, dry_run=True)
            self.assertEqual(before, self.home.snapshot())
            self.assertEqual(len(preview['verified_compactions']), 1)
            self.assertEqual(preview['pending_messages'], 2)
            result = gap_reconcile.reconcile(self.tree, self.home, self.sid, preview['preview_token'])
            self.assertTrue(result['changed'])
            self.assertTrue(sessions.status(self.home, self.sid)['valid'])
            self.assertFalse(self.report()['source_gap'])
            self.assertEqual(self.report()['pending_messages'], 2)
            page = monitor.discussion_page(self.home, self.m, self.project, self.sid, 1)
            self.cp(review_discussion=[page['review_token']])
            self.assertEqual(self.report()['pending_messages'], 1)
            page = monitor.discussion_page(self.home, self.m, self.project, self.sid, 10)
            self.cp(review_discussion=[page['review_token']])
            self.assertEqual(self.report()['pending_messages'], 0)

    def test_gap_reconciliation_refuses_unknown_or_noncompaction_records(self):
        with patch.object(monitor, 'MAX_RECORD_BYTES', 1024):
            self.gap_fixture(unknown_visible=True)
            with self.assertRaisesRegex(SafetyError, 'unknown project context'):
                gap_reconcile.reconcile(self.tree, self.home, self.sid, dry_run=True)

    def test_gap_reconciliation_rejects_stale_preview_and_rolls_back(self):
        with patch.object(monitor, 'MAX_RECORD_BYTES', 1024):
            self.gap_fixture()
            preview = gap_reconcile.reconcile(self.tree, self.home, self.sid, dry_run=True)
            old_monitor = self.home.read(monitor.location(self.m))
            old_binding = self.home.read(sessions.location(self.sid))
            put = Transaction.put
            def fail_binding(tx, rel, *args, **kw):
                if rel == sessions.location(self.sid):
                    raise RuntimeError('injected second write failure')
                return put(tx, rel, *args, **kw)
            with patch.object(Transaction, 'put', fail_binding):
                with self.assertRaises(RuntimeError):
                    gap_reconcile.reconcile(self.tree, self.home, self.sid, preview['preview_token'])
            self.assertEqual(self.home.read(monitor.location(self.m)), old_monitor)
            self.assertEqual(self.home.read(sessions.location(self.sid)), old_binding)
            self.message('new source event')
            with self.assertRaisesRegex(SafetyError, 'stale'):
                gap_reconcile.reconcile(self.tree, self.home, self.sid, preview['preview_token'])
            self.assertEqual(self.home.read(monitor.location(self.m)), old_monitor)

    def test_gap_reconciliation_refuses_noncompaction_and_tampering(self):
        with patch.object(monitor, 'MAX_RECORD_BYTES', 1024):
            self.gap_fixture(record_type='response_item')
            with self.assertRaisesRegex(SafetyError, 'not a verifiable compaction'):
                gap_reconcile.reconcile(self.tree, self.home, self.sid, dry_run=True)

    def test_reconciled_gap_detects_compaction_tampering_before_review(self):
        with patch.object(monitor, 'MAX_RECORD_BYTES', 1024):
            self.gap_fixture()
            preview = gap_reconcile.reconcile(self.tree, self.home, self.sid, dry_run=True)
            gap_reconcile.reconcile(self.tree, self.home, self.sid, preview['preview_token'])
            old = self.home.read(monitor.location(self.m))
            raw = self.path.read_bytes()
            self.path.write_bytes(raw.replace(b'xxxxxxxx', b'yyyyyyyy', 1))
            with self.assertRaisesRegex(SafetyError, 'compaction record changed'):
                monitor.discussion_page(self.home, self.m, self.project, self.sid, 10)
            self.assertEqual(old, self.home.read(monitor.location(self.m)))

    def test_binding_preserves_pending_messages_review_baseline_and_backlog(self):
        self.parent_session()
        monitor.configure(self.home, self.m, self.project, True)
        self.scan()
        self.message('决定已有项目讨论')
        self.scan()
        self.cp(review_discussion=[self.token()])
        prior = self.report()['streams'][0].copy()
        self.message('决定尚未核对的旧消息')
        self.scan()
        self.write({'type': 'turn_context', 'payload': {'cwd': str(self.root)}})
        self.message('决定 PRIVATE-PRE-BIND-PARENT')
        self.bind(enable_monitor=True)
        self.message('下一步新项目消息')
        r = self.catch_up()
        self.assertEqual(r['pending_messages'], 2)
        self.assertEqual(r['streams'][0]['reviewed_cursor'], prior['reviewed_cursor'])
        self.assertNotIn('PRIVATE-PRE-BIND-PARENT', json.dumps(monitor.load(self.home, self.m)))

    def test_bound_parent_quota_and_failure_recovery_reach_child(self):
        self.parent_session()
        self.bind(enable_monitor=True)
        self.quota_event(95)
        payload = self.payload();payload.pop('transcript_path')
        out = run_hook(self.home, 'codex', 'PostToolUse', payload)
        self.assertIn('Quota critical', out['hookSpecificOutput']['additionalContext'])
        run_hook(self.home, 'codex', 'PostModelRequest', self.payload(status='failed', error='usage limit'))
        cp = json.loads(self.tree.read('.agent/CHECKPOINT.json'))
        self.assertEqual(cp['agent'], 'codex:PostModelRequest')
        self.assertTrue(cp['unsummarized_progress']['pending'])
        out = run_hook(self.home, 'codex', 'UserPromptSubmit', self.payload())
        self.assertIn('--review-recovery', out['hookSpecificOutput']['additionalContext'])
        self.assertLessEqual(len(out['hookSpecificOutput']['additionalContext'].encode()), 2400)

    def test_conflicting_project_binding_refused_without_writes(self):
        self.parent_session()
        self.bind()
        other = self.second_project()
        before = self.home.snapshot()
        with self.assertRaises(SafetyError):
            sessions.bind(self.home, other, self.sid, str(self.path))
        self.assertEqual(before, self.home.snapshot())

    def test_unrelated_project_scope_and_imported_ownership_refused(self):
        other = self.second_project()
        def state():
            return {p:v for p,v in self.home.snapshot().items() if not p.startswith('locks/')}
        before = state()
        # Native metadata still names self.project, not its parent.
        with self.assertRaises(SafetyError):
            sessions.bind(self.home, other, self.sid, str(self.path))
        self.assertEqual(before, state())
        self.parent_session()
        rp = core.receipt_path(self.project)
        self.home.remove(rp, self.home.hash(rp))
        with self.assertRaises(SafetyError):
            self.bind()
        self.assertIsNone(sessions.read(self.home, self.sid)[0])

    def test_binding_alone_does_not_enable_monitoring_or_cross_session_routing(self):
        self.parent_session()
        self.bind()
        self.assertFalse(self.report()['enabled'])
        self.assertFalse(self.home.exists(monitor.location(self.m)))
        payload = self.payload();payload['session_id'] = 'different-session'
        before = self.tree.snapshot()
        self.assertEqual(run_hook(self.home, 'codex', 'UserPromptSubmit', payload), {})
        self.assertEqual(before, self.tree.snapshot())

    def test_invalid_hook_scope_never_falls_back_to_another_project(self):
        self.parent_session()
        self.bind(enable_monitor=True)
        other = self.second_project()
        before = self.home.snapshot(), self.tree.snapshot()
        payload = self.payload();payload['cwd'] = str(other)
        out = run_hook(self.home, 'codex', 'Stop', payload)
        self.assertEqual(out, {})
        self.assertEqual(before, (self.home.snapshot(), self.tree.snapshot()))

    def test_source_replacement_preserved_and_binding_marked_invalid(self):
        self.parent_session()
        self.bind()
        old = self.path.read_bytes()
        self.path.unlink();self.path.write_bytes(old)
        # A fresh inode is required; the old one can be reused after unlink.
        replacement = self.path.with_name('replacement')
        replacement.write_bytes(old)
        os.replace(replacement, self.path)
        self.assertFalse(sessions.status(self.home, self.sid)['valid'])
        before = self.tree.snapshot()
        out = run_hook(self.home, 'codex', 'UserPromptSubmit', self.payload())
        self.assertIn('binding unavailable', out['hookSpecificOutput']['additionalContext'])
        self.assertEqual(before, self.tree.snapshot())

    def test_source_boundary_rewrite_refused_even_when_header_unchanged(self):
        self.parent_session()
        self.message('old baseline')
        record = self.bind()['binding']
        with self.path.open('r+b') as f:
            f.seek(record['start_cursor'] - 2);f.write(b'X')
        self.assertFalse(sessions.status(self.home, self.sid)['valid'])

    def test_unsafe_transcript_paths_links_ids_and_partial_records_refused(self):
        self.parent_session()
        outside = self.root/self.path.name
        outside.write_bytes(self.path.read_bytes())
        with self.assertRaises(SafetyError):
            sessions.bind(self.home, self.project, self.sid, str(outside))
        alias = self.path.with_name('rollout-alias-' + self.sid + '.jsonl')
        alias.symlink_to(self.path)
        with self.assertRaises((SafetyError, OSError)):
            sessions.bind(self.home, self.project, self.sid, str(alias))
        alias.unlink();os.link(self.path, alias)
        with self.assertRaises(SafetyError):
            self.bind()
        alias.unlink()
        with self.path.open('ab') as f:f.write(b'{partial')
        with self.assertRaises(SafetyError):self.bind()
        for sid in ['../escape', '', 'a/b']:
            with self.assertRaises(SafetyError):sessions.location(sid)
        self.assertIsNone(sessions.read(self.home, self.sid)[0])

    def test_unbind_retains_memory_monitor_and_can_disable_vanished_root(self):
        self.parent_session()
        self.bind(enable_monitor=True)
        before = self.tree.snapshot()
        self.assertTrue(sessions.unbind(self.home, self.project, self.sid, True)['dry_run'])
        self.assertTrue(sessions.status(self.home, self.sid)['bound'])
        self.assertTrue(sessions.unbind(self.home, self.project, self.sid)['changed'])
        self.assertFalse(sessions.unbind(self.home, self.project, self.sid)['changed'])
        self.assertEqual(before, self.tree.snapshot())
        self.assertTrue(self.report()['enabled'])
        self.bind()
        moved = self.root/'moved';self.project.rename(moved)
        self.assertTrue(sessions.unbind(self.home, self.project, self.sid)['changed'])
        self.assertFalse(sessions.status(self.home, self.sid)['bound'])
        self.assertTrue((moved/'.agent/CHECKPOINT.json').is_file())

    def test_atomic_bind_monitor_rollback_and_session_lock_conflict(self):
        self.parent_session()
        original = Transaction.put
        def fail(tx, rel, *args, **kwargs):
            if rel == monitor.location(self.m):raise SafetyError('synthetic monitor write failure')
            return original(tx, rel, *args, **kwargs)
        with patch.object(Transaction, 'put', fail):
            with self.assertRaises(SafetyError):self.bind(enable_monitor=True)
        self.assertIsNone(sessions.read(self.home, self.sid)[0])
        self.assertFalse(self.report()['enabled'])
        self.assertFalse(core.pending(self.home, self.project))
        with lock(self.home, sessions.lock_key(self.sid)):
            with self.assertRaises(SafetyError):self.bind()

    def test_invalid_stored_cursor_rejected_before_source_read(self):
        self.parent_session()
        self.bind()
        rel = sessions.location(self.sid);p = self.home.root/rel
        record = json.loads(p.read_text());record['start_cursor'] = -1;p.write_text(json.dumps(record))
        with patch('chorotheia.sessions.native_source', side_effect=AssertionError('Must not open source')):
            self.assertFalse(sessions.status(self.home, self.sid)['valid'])

    def test_cli_discovery_bind_status_and_unbind(self):
        self.parent_session()
        cli = [sys.executable, '-B', '-m', 'chorotheia', 'session']
        args = ['--project', str(self.project), '--home', str(self.home.root), '--session-id', self.sid]
        for action, extra in [('bind', ['--dry-run', '--enable-monitor']), ('bind', ['--enable-monitor']),
                              ('status', []), ('unbind', [])]:
            r = subprocess.run(cli+[action]+args+extra, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(sessions.status(self.home, self.sid)['bound'])

    def test_native_continuation_filename_requires_logical_metadata_identity(self):
        self.parent_session()
        path = self.path.with_name('rollout-test-' + self.sid + '_01a144ea-2b96-7131-8046-59620e1e0f2d.jsonl')
        self.path.rename(path);self.path = path
        self.assertEqual(sessions.find_source(self.sid), str(path))
        self.bind(enable_monitor=True)
        self.message('决定续段中的进展')
        self.assertEqual(self.scan()['pending_messages'], 1)
        self.assertTrue(sessions.status(self.home, self.sid)['valid'])
        other = path.with_name('rollout-wrong-' + self.sid + '.jsonl')
        other.write_text(json.dumps({'type':'session_meta','payload':{'id':'different-id','cwd':str(self.root)}})+'\n')
        with self.assertRaises(SafetyError):
            sessions.find_source(self.sid)
        with self.assertRaises(SafetyError):
            sessions.bind(self.home, self.project, self.sid, str(other))

    def test_malformed_binding_json_is_rejected_without_source_access(self):
        self.parent_session()
        self.bind()
        path = self.home.root/sessions.location(self.sid)
        before = self.tree.snapshot()
        for raw in [b'{broken}', b'[' * 2000]:
            path.write_bytes(raw)
            with patch('chorotheia.sessions.native_source', side_effect=AssertionError('No source read')):
                self.assertFalse(sessions.status(self.home, self.sid)['valid'])
                out = run_hook(self.home, 'codex', 'UserPromptSubmit', self.payload())
                self.assertIn('binding unavailable', out['hookSpecificOutput']['additionalContext'])
        self.assertEqual(before, self.tree.snapshot())

    def test_binding_cannot_evict_eight_existing_discussion_sources(self):
        self.parent_session()
        monitor.configure(self.home, self.m, self.project, True)
        for i in range(8):
            sid = 'existing' + str(i)
            path = self.sessions/('rollout-existing-' + sid + '.jsonl')
            path.write_text(json.dumps({'type':'session_meta','payload':{'id':sid,'cwd':str(self.project)}})+'\n')
            monitor.scan(self.home, self.m, self.project, sid, str(path))
        before = self.home.read(monitor.location(self.m))
        with self.assertRaises(SafetyError):self.bind(enable_monitor=True)
        self.assertEqual(before, self.home.read(monitor.location(self.m)))
        self.assertIsNone(sessions.read(self.home, self.sid)[0])


if __name__ == '__main__':
    unittest.main()
