"""Explicit, evidence-checked device migration for a monitored native source."""
import copy
from . import core, monitor, sessions
from .guard import SafetyError, Transaction, digest, encode


def rebind(tree, home, session_id, expected_preview=None, dry_run=False):
    """Caller holds session lock then project lock for writes."""
    sessions.location(session_id)
    manifest, _, _ = core.require(tree, home, writable=True)
    core.check_pending(home, tree.root)
    data = monitor.load(home, manifest)
    key = digest(('codex:' + session_id).encode())
    stream = data['streams'].get(key)
    if not data['settings'].get('enabled') or not stream or stream.get('session_id') != session_id:
        raise SafetyError('Enabled registered discussion source required')
    if stream.get('gap') or stream.get('backlog') or not stream.get('pending_count') or not stream.get('anchor'):
        raise SafetyError('Require a complete source and at least one pending message for evidence replay')
    binding, binding_hash = sessions.read(home, session_id)
    binding = binding if binding and binding['active'] else None
    with sessions.native_source(session_id, stream['source']) as (f, st, meta, header, _):
        if st.st_ino != stream['inode'] or st.st_size < stream['cursor']:
            raise SafetyError('Source inode or size changed')
        f.seek(max(0, stream['cursor'] - 1024))
        if digest(f.read(min(stream['cursor'], 1024))) != stream['anchor']:
            raise SafetyError('Source cursor anchor changed')
        current_device = st.st_dev
    candidate_binding = None
    if binding:
        if (binding['project'] != str(tree.root) or binding['source']['path'] != stream['source'] or
                binding['source']['device'] != stream['device'] or binding['source']['inode'] != stream['inode']):
            raise SafetyError('Binding and observed source do not match')
        candidate_binding = copy.deepcopy(binding)
        candidate_binding['source']['device'] = current_device
        sessions.validate(home, candidate_binding, tree.root, transcript=stream['source'])
    shadow = copy.deepcopy(stream)
    shadow['device'] = current_device
    verified = monitor.replay_pending(home, manifest, tree.root, shadow, 1, binding_override=candidate_binding)
    proof = {'project_id': manifest['project_id'], 'session_id': session_id,
             'old_device': stream['device'], 'new_device': current_device, 'inode': stream['inode'],
             'cursor': stream['cursor'], 'anchor': stream['anchor'], 'header_sha256': header,
             'pending_count': stream['pending_count'], 'pending_digest': stream['pending_digest'],
             'monitor_sha256': data['_expected_sha256'], 'binding_sha256': binding_hash if binding else None}
    token = digest(encode(proof))
    result = {'dry_run': dry_run, 'changed': False, 'old_device': stream['device'], 'new_device': current_device,
              'inode': stream['inode'], 'cursor': stream['cursor'], 'pending_messages': stream['pending_count'],
              'verified_messages': len(verified['messages']) + verified['remaining_count'],
              'binding_included': bool(binding), 'preview_token': token,
              'note': 'Evidence is not proof of an unchanged entire transcript; source errors clear only after successful scan.'}
    if dry_run:
        return result
    if not expected_preview or token != expected_preview:
        raise SafetyError('Preview token missing or stale; rerun source-rebind --dry-run')
    if stream['device'] == current_device:
        return result
    # Recheck source identity at the final write boundary. Non-cooperating
    # writers remain outside the lock, so no claim of atomic filesystem CAS.
    with sessions.native_source(session_id, stream['source']) as (f, final, _, final_header, _):
        if (final.st_dev != current_device or final.st_ino != stream['inode'] or
                final.st_size < stream['cursor'] or final_header != header):
            raise SafetyError('Source identity changed before migration')
        f.seek(max(0, stream['cursor'] - 1024))
        if digest(f.read(min(stream['cursor'], 1024))) != stream['anchor']:
            raise SafetyError('Source cursor changed before migration')
    stream['device'] = current_device
    with Transaction(tree, home, 'source-device-rebind') as tx:
        tx.put(monitor.location(manifest), monitor.encode_state(data), data['_expected_sha256'], private=True)
        if candidate_binding:
            tx.put(sessions.location(session_id), encode(candidate_binding), binding_hash, private=True)
    result.update(changed=True, transaction=tx.id)
    return result
