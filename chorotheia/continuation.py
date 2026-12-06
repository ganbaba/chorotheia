"""Explicit native continuation registration; retain every earlier observation."""
import copy
import os
from . import core, monitor, sessions
from .guard import SafetyError, Transaction, digest, encode


def adopt(tree, home, session_id, transcript, expected_preview=None, dry_run=False):
    """Caller locks session then project. Native metadata is evidence, not authority."""
    sessions.location(session_id)
    m, _, _ = core.require(tree, home, writable=True)
    core.check_pending(home, tree.root)
    data = monitor.load(home, m)
    if not data['settings'].get('enabled'):
        raise SafetyError('Enabled discussion observation required')
    old_key = monitor.source_key(data, session_id)
    old = data['streams'].get(old_key)
    if not old:
        raise SafetyError('Original registered source required')
    with sessions.native_source(session_id, transcript) as (f, st, meta, header, path):
        start = f.tell()
        new_source = {'path': str(path), 'device': st.st_dev, 'inode': st.st_ino, 'header_sha256': header}
        payload = meta['payload']
        native_cwd = payload.get('cwd')
        if not isinstance(native_cwd, str) or len(native_cwd.encode()) > 4096 or not os.path.isabs(native_cwd):
            raise SafetyError('Invalid native continuation scope')
        history = payload.get('history_base')
        if old['source'] == str(path):
            # A repeated adoption is read-only, and still verifies identity.
            if not old.get('previous_source_id'):
                raise SafetyError('Select a different native continuation source')
            f.seek(max(0, old['cursor'] - 1024))
            if ((old['device'], old['inode'], old.get('header_sha256')) != (st.st_dev, st.st_ino, header) or
                    st.st_size < old['cursor'] or digest(f.read(min(old['cursor'], 1024))) != old['anchor']):
                raise SafetyError('Registered continuation identity changed')
            return {'changed': False, 'dry_run': dry_run, 'source_id': old_key, 'already_active': True}
        if not isinstance(history, dict) or history.get('thread_id') != session_id:
            raise SafetyError('Native continuation history_base for this session required')
        boundary = history.get('end_byte_offset')
        if type(boundary) is not int or not 0 < boundary <= old['cursor']:
            raise SafetyError('Continuation history boundary outside original observation')
    if old.get('gap') or old.get('backlog') or old.get('retained_source') or not old.get('anchor'):
        raise SafetyError('Original source must have no gap or backlog and a saved anchor')
    error = data.get('source_error_details', {}).get(old_key, {})
    if old_key in data.get('source_errors', {}) and error.get('code') != 'path_changed':
        raise SafetyError('Inspect original source error before continuation adoption')
    binding, binding_hash = sessions.read(home, session_id)
    binding = binding if binding and binding['active'] else None
    if binding:
        sessions.validate(home, binding, tree.root, transcript=old['source'])
    with sessions.native_source(session_id, old['source']) as (f, st, meta, old_header, _):
        if (st.st_dev, st.st_ino, st.st_size) != (old['device'], old['inode'], old['cursor']):
            raise SafetyError('Original source changed or has unobserved bytes; scan it first')
        if meta['payload'].get('cwd') != native_cwd:
            raise SafetyError('Continuation native scope differs from original')
        if old.get('header_sha256') and old['header_sha256'] != old_header:
            raise SafetyError('Original source header changed')
        f.seek(boundary - 1)
        if f.read(1) != b'\n':
            raise SafetyError('Continuation history boundary is not a complete record')
        f.seek(max(0, old['cursor'] - 1024))
        if digest(f.read(min(old['cursor'], 1024))) != old['anchor']:
            raise SafetyError('Original source cursor changed')
    if old.get('pending_count'):
        monitor.replay_pending(home, m, tree.root, old, 1, binding_override=binding)
    elif old.get('pending_digest'):
        raise SafetyError('Invalid original pending evidence')
    new_key = digest(encode(['codex-continuation', session_id, new_source['path']]))
    if new_key in data['streams'] or any(s['source'] == new_source['path'] for s in data['streams'].values()):
        raise SafetyError('Continuation is already retained; cannot reactivate or reset it')
    if len(data['streams']) >= 8:
        raise SafetyError('At most 8 sources; no earlier source is evicted')
    proof = {'monitor_sha256': data['_expected_sha256'], 'binding_sha256': binding_hash,
             'old_source_id': old_key, 'old_header': old_header, 'new_source': new_source,
             'start_cursor': start, 'history_base': history, 'project_id': m['project_id']}
    token = digest(encode(proof))
    result = {'changed': False, 'dry_run': dry_run, 'old_source_id': old_key, 'source_id': new_key,
              'retained_pending_messages': old.get('pending_count', 0), 'start_cursor': start,
              'preview_token': token, 'binding_included': bool(binding),
              'note': 'Explicit authorization of local continuation evidence; no proof of complete history equivalence. No discussion acknowledged.'}
    if dry_run:
        return result
    if expected_preview != token:
        raise SafetyError('Preview token missing or stale; rerun source-continue --dry-run')
    # Reopen both paths at the write boundary; append after the new header is
    # allowed because every such byte remains unobserved, never acknowledged.
    with sessions.native_source(session_id, transcript) as (_, st, _, header, _):
        if (st.st_dev, st.st_ino, header) != (new_source['device'], new_source['inode'], new_source['header_sha256']):
            raise SafetyError('Continuation changed before write')
    with sessions.native_source(session_id, old['source']) as (f, st, _, header, _):
        f.seek(max(0, old['cursor'] - 1024))
        if ((st.st_dev, st.st_ino, st.st_size, header) != (old['device'], old['inode'], old['cursor'], old_header) or
                digest(f.read(min(old['cursor'], 1024))) != old['anchor']):
            raise SafetyError('Original source changed before write')
    candidate = None
    if binding:
        candidate = copy.deepcopy(binding)
        candidate.update(source=new_source, start_cursor=start, start_anchor=new_source['header_sha256'])
        # The header can exceed 1024 bytes, so use the actual boundary anchor.
        with sessions.native_source(session_id, transcript) as (f, _, _, _, _):
            f.seek(max(0, start - 1024)); candidate['start_anchor'] = digest(f.read(min(start, 1024)))
        sessions.validate(home, candidate, tree.root, transcript=new_source['path'])
    old['retained_source'] = True
    if binding:
        old['retained_binding'] = binding
    data['streams'][new_key] = {
        'session_id': session_id, 'source': new_source['path'], 'device': new_source['device'],
        'inode': new_source['inode'], 'header_sha256': new_source['header_sha256'],
        'cursor': start, 'baseline_cursor': start, 'reviewed_cursor': None, 'pending_count': 0,
        'context_cwd': native_cwd, 'initial_context': native_cwd, 'candidates': [], 'gap': False, 'backlog': True,
        'anchor': candidate['start_anchor'] if candidate else None, 'previous_source_id': old_key,
        'source_generation': new_key}
    if not candidate:
        with sessions.native_source(session_id, transcript) as (f, _, _, _, _):
            f.seek(max(0, start - 1024)); data['streams'][new_key]['anchor'] = digest(f.read(min(start, 1024)))
    data.setdefault('active_sources', {})[digest(('codex:' + session_id).encode())] = new_key
    # This specific routing error was checked above; other failures are not erased.
    data.get('source_errors', {}).pop(old_key, None)
    data.get('source_error_details', {}).pop(old_key, None)
    with Transaction(tree, home, 'source-continuation') as tx:
        tx.put(monitor.location(m), monitor.encode_state(data), data['_expected_sha256'], private=True)
        if candidate:
            tx.put(sessions.location(session_id), encode(candidate), binding_hash, private=True)
    result.update(changed=True, transaction=tx.id)
    return result
