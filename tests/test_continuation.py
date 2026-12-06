import copy
import json
import subprocess
import sys
import unittest
from unittest.mock import patch
try:
    from . import test_monitor as fixtures
except ImportError:
    import test_monitor as fixtures
from chorotheia import continuation, core, monitor, sessions
from chorotheia.guard import SafetyError, Transaction, lock


class ContinuationTests(unittest.TestCase):
    setUp = fixtures.MonitorTests.setUp
    tearDown = fixtures.MonitorTests.tearDown
    write = fixtures.MonitorTests.write
    message = fixtures.MonitorTests.message
    enable = fixtures.MonitorTests.enable
    scan = fixtures.MonitorTests.scan
    report = fixtures.MonitorTests.report
    cp = fixtures.MonitorTests.cp

    def prepare(self, bound=False):
        self.enable()
        if bound:
            sessions.bind(self.home, self.project, self.sid, str(self.path))
        self.message('old pending decision')
        self.scan()
        self.old = copy.deepcopy(monitor.load(self.home, self.m))
        self.old_key = monitor.source_key(self.old, self.sid)
        self.new = self.path.with_name('rollout-next-' + self.sid + '_12345678-1234-1234-1234-123456789abc.jsonl')
        self.header = {'type': 'session_meta', 'payload': {'id': self.sid, 'cwd': str(self.project),
                       'history_base': {'thread_id': self.sid, 'end_byte_offset': self.path.stat().st_size}}}
        self.new.write_text(json.dumps(self.header) + '\n')
        self.append()

    def append(self, text='new pending decision'):
        with self.new.open('a') as f:
            f.write(json.dumps({'type': 'response_item', 'payload': {'type': 'message', 'role': 'user',
                                   'content': [{'type': 'input_text', 'text': text}]}}) + '\n')

    def adopt(self, **kw):
        return continuation.adopt(self.tree, self.home, self.sid, str(self.new), **kw)

    def commit(self):
        p = self.adopt(dry_run=True)
        if p.get('already_active'):
            return self.adopt()
        return self.adopt(expected_preview=p['preview_token'])

    def test_preserves_old_pending_and_tokens_and_reads_each_source(self):
        self.prepare()
        page = monitor.discussion_page(self.home, self.m, self.project, self.sid, 1)
        before = self.home.snapshot()
        p = self.adopt(dry_run=True)
        self.assertEqual(before, self.home.snapshot())
        self.append('appended after preview')
        result = self.adopt(expected_preview=p['preview_token'])
        self.assertTrue(self.home.exists('backups/transactions/' + result['transaction'] + '.json'))
        data = monitor.load(self.home, self.m)
        self.assertTrue(data['streams'][result['source_id']]['backlog'])
        old = data['streams'][self.old_key]
        self.assertEqual({k:v for k,v in old.items() if k != 'retained_source'}, self.old['streams'][self.old_key])
        self.assertEqual(monitor.review_token(old), monitor.review_token(self.old['streams'][self.old_key]))
        monitor.scan(self.home, self.m, self.project, self.sid, str(self.new))
        self.assertEqual(self.report()['pending_messages'], 3)
        monitor.scan(self.home, self.m, self.project, self.sid, str(self.path))
        self.assertEqual(monitor.source_key(monitor.load(self.home, self.m), self.sid), result['source_id'])
        self.cp(review_discussion=[page['review_token']])
        self.assertEqual(self.report()['pending_messages'], 2)
        self.assertEqual(len(monitor.discussion_page(self.home, self.m, self.project, self.sid, 5)['messages']), 2)
        snapshot = self.home.snapshot()
        self.assertFalse(self.commit()['changed'])
        self.assertEqual(snapshot, self.home.snapshot())

    def test_bound_handoff_keeps_old_review_and_updates_binding_atomically(self):
        self.prepare(bound=True)
        old_binding, _ = sessions.read(self.home, self.sid)
        self.commit()
        self.assertEqual(sessions.active(self.home, self.sid)['source']['path'], str(self.new))
        data = monitor.load(self.home, self.m)
        self.assertEqual(data['streams'][self.old_key]['retained_binding'], old_binding)
        page = monitor.discussion_page(self.home, self.m, self.project, self.sid, 1, self.old_key)
        self.cp(review_discussion=[page['review_token']])
        self.assertEqual(monitor.load(self.home, self.m)['streams'][self.old_key]['pending_count'], 0)
        monitor.scan(self.home, self.m, self.project, self.sid, str(self.new))
        self.assertEqual(self.report()['pending_messages'], 1)

    def test_stale_missing_preview_and_rollback_preserve_both_states(self):
        self.prepare(bound=True)
        p = self.adopt(dry_run=True)
        with self.assertRaises(SafetyError):
            self.adopt()
        monitor.configure(self.home, self.m, self.project, warning=75)
        with self.assertRaises(SafetyError):
            self.adopt(expected_preview=p['preview_token'])
        p = self.adopt(dry_run=True)
        old = self.home.read(monitor.location(self.m)), self.home.read(sessions.location(self.sid))
        put = Transaction.put
        def fail(tx, rel, *a, **kw):
            put(tx, rel, *a, **kw)
            if rel == sessions.location(self.sid):
                raise RuntimeError('injected')
        with patch.object(Transaction, 'put', fail):
            with self.assertRaises(RuntimeError):
                self.adopt(expected_preview=p['preview_token'])
        self.assertEqual(old, (self.home.read(monitor.location(self.m)), self.home.read(sessions.location(self.sid))))

    def test_invalid_metadata_scope_boundary_and_source_replacement_refused(self):
        self.prepare()
        original = copy.deepcopy(self.header)
        for field, value in [('cwd', '/'), ('history_base', {}), ('id', 'other')]:
            bad = copy.deepcopy(original); bad['payload'][field] = value
            self.new.write_text(json.dumps(bad)+'\n')
            with self.assertRaises(SafetyError):
                self.adopt(dry_run=True)
        self.header['payload']['history_base']['end_byte_offset'] = 1
        self.new.write_text(json.dumps(self.header)+'\n')
        with self.assertRaises(SafetyError):
            self.adopt(dry_run=True)

    def test_unregistered_rollout_and_changed_original_not_silently_adopted(self):
        self.prepare()
        with self.assertRaises(SafetyError):
            monitor.scan(self.home, self.m, self.project, self.sid, str(self.new))
        self.message('old source grew')
        with self.assertRaises(SafetyError):
            self.adopt(dry_run=True)
        self.scan()
        self.commit()
        self.assertEqual(monitor.load(self.home, self.m)['streams'][self.old_key]['pending_count'], 2)

    def test_capacity_and_nonrouting_error_are_not_erased(self):
        self.prepare()
        monitor.source_failure(self.home, self.m, self.project, self.sid, SafetyError('Transcript inode changed; original cursor preserved'))
        with self.assertRaises(SafetyError):
            self.adopt(dry_run=True)
        self.scan()
        data = monitor.load(self.home, self.m)
        for n in range(7):
            data['streams']['fixture'+str(n)] = dict(data['streams'][self.old_key], session_id='fixture'+str(n), source='/other/'+str(n))
        monitor.save(self.home, self.m, data, self.project)
        with self.assertRaises(SafetyError):
            self.adopt(dry_run=True)

    def test_path_routing_error_clears_only_after_explicit_adoption(self):
        self.prepare()
        monitor.source_failure(self.home, self.m, self.project, self.sid, SafetyError('Transcript path changed; original cursor preserved'))
        self.commit()
        self.assertFalse(self.report()['source_errors'])
        self.assertEqual(self.report()['pending_messages'], 1)

    def test_new_file_replacement_and_symlink_refused(self):
        self.prepare()
        preview = self.adopt(dry_run=True)
        raw = self.new.read_bytes()
        self.new.rename(self.new.with_suffix('.saved'))
        self.new.write_bytes(raw)
        with self.assertRaises(SafetyError):
            self.adopt(expected_preview=preview['preview_token'])
        self.new.unlink()
        self.new.symlink_to(self.new.with_suffix('.saved'))
        with self.assertRaises((SafetyError, OSError)):
            self.adopt(dry_run=True)

    def test_cli_obeys_project_lock_and_preview_is_read_only(self):
        self.prepare()
        p = self.adopt(dry_run=True)
        old = self.home.read(monitor.location(self.m))
        opts = ['--project', str(self.project), '--home', str(self.home.root), '--session-id', self.sid,
                '--transcript', str(self.new)]
        with lock(self.home, self.project):
            result = subprocess.run([sys.executable, '-B', '-m', 'chorotheia', 'source-continue', *opts,
                                     '--expected-preview', p['preview_token']], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('writer holds', result.stderr)
        self.assertEqual(old, self.home.read(monitor.location(self.m)))
