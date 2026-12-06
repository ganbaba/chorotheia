"""Evidence-backed reconciliation of complete oversized compaction records."""
import copy
import datetime
import json
import os
from pathlib import Path
from . import core, monitor, sessions
from .guard import SafetyError, Transaction, absolute, digest, encode

MAX_RECORD = 32 * 1024 * 1024
MAX_RANGE = 512 * 1024 * 1024


def reconcile(tree, home, session_id, expected_preview=None, dry_run=False):
    """Caller holds session then project lock when writing; never reviews discussion."""
    sessions.location(session_id)
    m, _, _ = core.require(tree, home, writable=True)
    core.check_pending(home, tree.root)
    data = monitor.load(home, m)
    key = digest(('codex:' + session_id).encode())
    s = data['streams'].get(key)
    binding, binding_hash = sessions.read(home, session_id)
    if (not data['settings'].get('enabled') or not s or s.get('session_id') != session_id or
            not s.get('gap') or s.get('backlog') or s.get('discarding_record') or
            not s.get('pending_count') or not s.get('anchor') or data.get('source_errors', {}).get(key)):
        raise SafetyError('Require an enabled source with a complete, inspectable gap and pending discussion')
    if not binding or not binding.get('active'):
        raise SafetyError('An active original session binding is required')
    if (binding['project'] != str(tree.root) or binding['source']['path'] != s['source'] or
            binding['source']['device'] != s['device'] or binding['source']['inode'] != s['inode'] or
            binding['start_cursor'] != s['baseline_cursor']):
        raise SafetyError('Binding does not match the observation baseline')
    baseline, end = s['baseline_cursor'], s['cursor']
    reviewed = s.get('reviewed_cursor') or baseline
    if (type(baseline) is not int or type(end) is not int or type(reviewed) is not int or
            not 0 <= baseline <= reviewed <= end or end - baseline > MAX_RANGE):
        raise SafetyError('Invalid or oversized source range')
    with sessions.native_source(session_id, s['source']) as (f, st, meta, header, _):
        if st.st_ino != s['inode'] or st.st_size < end or header != binding['source']['header_sha256']:
            raise SafetyError('Source identity or metadata changed')
        f.seek(max(0, end - 1024))
        if digest(f.read(min(end, 1024))) != s['anchor']:
            raise SafetyError('Observation cursor anchor changed')
        f.seek(max(0, baseline - 1024))
        if digest(f.read(min(baseline, 1024))) != binding['start_anchor']:
            raise SafetyError('Binding boundary changed')
        candidate = copy.deepcopy(binding)
        candidate['source']['device'] = st.st_dev
        sessions.validate(home, candidate, tree.root, transcript=s['source'])
        f.seek(baseline)
        context = binding['session_cwd']
        count, rolling, compactions = 0, None, []
        while f.tell() < end:
            start = f.tell()
            raw = f.readline(min(MAX_RECORD + 1, end - start))
            stop = f.tell()
            if len(raw) > MAX_RECORD or not raw.endswith(b'\n'):
                raise SafetyError('Incomplete or over-limit source record')
            try:
                record = json.loads(raw)
                if not isinstance(record, dict):
                    raise ValueError('expected object')
            except (ValueError, UnicodeError, RecursionError):
                raise SafetyError('Invalid source record; gap cannot be reconciled')
            if len(raw) > monitor.MAX_RECORD_BYTES:
                payload = record.get('payload')
                if (record.get('type') != 'compacted' or not isinstance(payload, dict) or
                        not isinstance(payload.get('replacement_history'), list)):
                    raise SafetyError('Oversized record is not a verifiable compaction event')
                compactions.append({'byte_start': start, 'byte_end': stop, 'sha256': digest(raw)})
                if len(compactions) > 32:
                    raise SafetyError('Too many compaction records')
                context = None
                continue
            payload = record.get('payload', {})
            if record.get('type') == 'turn_context' and isinstance(payload, dict) and isinstance(payload.get('cwd'), str):
                context = payload['cwd']
            message = monitor.visible(record)
            if message and context is None:
                raise SafetyError('A visible message has unknown project context')
            cwd = Path(os.path.abspath(context)) if isinstance(context, str) and len(context.encode()) <= 4096 and os.path.isabs(context) else None
            own = cwd is not None and (cwd == tree.root or tree.root in cwd.parents or str(cwd) == binding['session_cwd'])
            if own:
                try:
                    cwd = absolute(cwd)
                except (SafetyError, OSError, ValueError):
                    raise SafetyError('Unsafe project context')
            explicit = cwd is not None and str(cwd) == binding['session_cwd']
            if message and cwd is not None and (cwd == tree.root or tree.root in cwd.parents or explicit) and stop > reviewed:
                rolling = digest(encode([rolling, start, stop, digest(message[2].encode())]))
                count += 1
        if not compactions or count != s['pending_count'] or rolling != s.get('pending_digest'):
            raise SafetyError('Visible discussion does not match the original observation')
        if context != s.get('context_cwd'):
            raise SafetyError('Final source context does not match the original observation')
        if len(compactions) != s.get('oversized_records'):
            raise SafetyError('Gap count does not match the original observation')
        last = s.get('last_oversized_record') or {}
        if (last.get('byte_start') != compactions[-1]['byte_start'] or
                last.get('byte_end') != compactions[-1]['byte_end'] or last.get('complete') is not True):
            raise SafetyError('Last gap boundary does not match the original observation')
        after = os.fstat(f.fileno())
        if (st.st_size, st.st_mtime_ns, st.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise SafetyError('Source changed during reconciliation')
        proof = {'project_id': m['project_id'], 'session_id': session_id, 'old_device': s['device'],
                 'new_device': st.st_dev, 'inode': st.st_ino, 'baseline': baseline, 'cursor': end,
                 'reviewed_cursor': reviewed, 'anchor': s['anchor'], 'header_sha256': header,
                 'source_size': st.st_size, 'source_mtime_ns': st.st_mtime_ns, 'source_ctime_ns': st.st_ctime_ns,
                 'pending_count': count, 'pending_digest': rolling, 'compactions': compactions,
                 'monitor_sha256': data['_expected_sha256'], 'binding_sha256': binding_hash}
    token = digest(encode(proof))
    result = {'dry_run': dry_run, 'changed': False, 'old_device': s['device'], 'new_device': proof['new_device'],
              'cursor': end, 'reviewed_cursor': reviewed, 'pending_messages': count,
              'verified_compactions': compactions, 'preview_token': token,
              'note': 'Verifies observed visible discussion and compaction records, not all transcript contents.'}
    if dry_run:
        return result
    if not expected_preview or token != expected_preview:
        raise SafetyError('Preview token missing or stale; rerun gap-reconcile --dry-run')
    sessions.validate(home, candidate, tree.root, transcript=s['source'])
    with sessions.native_source(session_id, s['source']) as (f, final, _, final_header, _):
        if (final.st_dev != proof['new_device'] or final.st_ino != proof['inode'] or
                final.st_size != proof['source_size'] or final.st_mtime_ns != proof['source_mtime_ns'] or
                final.st_ctime_ns != proof['source_ctime_ns'] or
                final_header != proof['header_sha256']):
            raise SafetyError('Source changed before reconciliation')
        f.seek(max(0, end - 1024))
        if digest(f.read(min(end, 1024))) != proof['anchor']:
            raise SafetyError('Source cursor changed before reconciliation')
    s['device'] = proof['new_device']
    s['gap'] = False
    s['reconciled_compactions'] = compactions
    s['gap_reconciliation'] = {'verified_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                               'proof_sha256': token, 'pending_count': count}
    with Transaction(tree, home, 'compaction-gap-reconcile') as tx:
        tx.put(monitor.location(m), monitor.encode_state(data), data['_expected_sha256'], private=True)
        if candidate != binding:
            tx.put(sessions.location(session_id), encode(candidate), binding_hash, private=True)
    result.update(changed=True, transaction=tx.id)
    return result
