"""Explicit private Codex routing; never changes native cwd or permissions."""
import contextlib
import datetime
import json
import os
from pathlib import Path
import re
import stat
import uuid
from .guard import Tree, SafetyError, Transaction, absolute, digest, encode, lock
from . import core


def location(session_id):
    if not isinstance(session_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}', session_id):
        raise SafetyError('Invalid native session id')
    return 'bindings/codex/' + session_id + '.json'


def lock_key(session_id):
    location(session_id)
    return 'codex-session:' + session_id


def filename(session_id, name):
    location(session_id)
    # Native resumed rollouts can retain the logical session id followed by
    # one continuation UUID. Metadata identity is still checked separately.
    suffix = r'(?:_[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12})?'
    return bool(re.fullmatch(r'rollout-.+-' + re.escape(session_id) + suffix + r'\.jsonl', name))


def read(home, session_id):
    rel = location(session_id)
    if home is None or not home.exists(rel):
        return None, None
    raw = home.read(rel, 16000)
    try:
        record = json.loads(raw)
    except (ValueError, RecursionError):
        raise SafetyError('Invalid private session binding JSON; no fallback routing')
    if (not isinstance(record, dict) or type(record.get('schema')) is not int or record.get('schema') != 1 or record.get('agent') != 'codex' or
            record.get('session_id') != session_id or type(record.get('active')) is not bool):
        raise SafetyError('Invalid private session binding; no fallback routing')
    source = record.get('source')
    if (not isinstance(source, dict) or type(record.get('start_cursor')) is not int or record['start_cursor'] < 1 or
            any(not isinstance(record.get(k), str) or len(record[k].encode()) > 4096 for k in ['project', 'session_cwd']) or
            any(not isinstance(record.get(k), str) or not re.fullmatch(pattern, record[k]) for k, pattern in
                [('id', r'[a-f0-9]{32}'), ('project_id', r'[a-f0-9]{32}'), ('start_anchor', r'[a-f0-9]{64}')]) or
            any(type(source.get(k)) is not int or source[k] < 0 for k in ['device', 'inode']) or
            not isinstance(source.get('path'), str) or len(source['path'].encode()) > 4096 or
            not isinstance(source.get('header_sha256'), str) or not re.fullmatch(r'[a-f0-9]{64}', source['header_sha256'])):
        raise SafetyError('Invalid private binding fields; no source read or fallback')
    return record, digest(raw)


@contextlib.contextmanager
def native_source(session_id, transcript):
    location(session_id)
    root = absolute(Path(os.environ.get('CODEX_HOME', str(Path.home()/'.codex'))) / 'sessions')
    path = Path(transcript)
    if not path.is_absolute() or not filename(session_id, path.name):
        raise SafetyError('Require absolute native transcript for this session')
    path = absolute(path)
    try:
        rel = path.relative_to(root).as_posix()
    except ValueError:
        raise SafetyError('Transcript outside authorized Codex sessions')
    with Tree(root) as source, source.parent(rel) as (parent, name):
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, 'rb') as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.getuid():
                raise SafetyError('Unsafe native transcript')
            first = f.readline(128001)
            if len(first) > 128000 or not first.endswith(b'\n'):
                raise SafetyError('Invalid or oversized native session metadata')
            try:
                meta = json.loads(first)
            except (ValueError, RecursionError):
                raise SafetyError('Invalid native session metadata JSON')
            if (not isinstance(meta, dict) or meta.get('type') != 'session_meta' or
                    not isinstance(meta.get('payload'), dict) or meta['payload'].get('id') != session_id):
                raise SafetyError('Native session identity mismatch')
            yield f, st, meta, digest(first), path


def find_source(session_id):
    location(session_id)
    root = absolute(Path(os.environ.get('CODEX_HOME', str(Path.home()/'.codex'))) / 'sessions')
    matches = []
    for path in root.rglob('rollout-*-' + session_id + '*.jsonl'):
        if not filename(session_id, path.name):
            continue
        matches.append(path)
        if len(matches) > 1:
            break
    if len(matches) != 1:
        raise SafetyError('Require exactly one native transcript; specify --transcript when ambiguous')
    return str(matches[0])


def project_root(path):
    root = absolute(path)
    if root in {Path('/'), Path.home()} or any(p.startswith('.') for p in root.parts[1:]):
        raise SafetyError('Protected project root cannot be session-bound')
    return root


def validate(home, record, project=None, cwd=None, transcript=None):
    root = project_root(record['project'])
    native_cwd = project_root(record['session_cwd'])
    if root != native_cwd and native_cwd not in root.parents:
        raise SafetyError('Bound project must be the native directory or its descendant')
    if project is not None and root != absolute(project):
        raise SafetyError('Session belongs to a different project; unbind explicitly first')
    if cwd is not None:
        actual = absolute(cwd)
        if actual != native_cwd and actual != root and root not in actual.parents:
            raise SafetyError('Native hook cwd differs from authorized binding scope')
    saved = record['source']
    if transcript is not None and str(absolute(transcript)) != saved['path']:
        raise SafetyError('Native hook transcript differs from binding')
    with Tree(root) as tree:
        m, _, _ = core.require(tree, home, writable=True)
        if m['project_id'] != record['project_id']:
            raise SafetyError('Bound project identity changed; no fallback routing')
    with native_source(record['session_id'], saved['path']) as (f, st, meta, header, _):
        if (st.st_dev != saved['device'] or st.st_ino != saved['inode'] or header != saved['header_sha256'] or
                meta['payload'].get('cwd') != str(native_cwd) or st.st_size < record['start_cursor']):
            raise SafetyError('Bound native source replaced, truncated or changed')
        f.seek(max(0, record['start_cursor'] - 1024))
        if digest(f.read(min(1024, record['start_cursor']))) != record['start_anchor']:
            raise SafetyError('Native source changed at binding boundary')
    return root


def active(home, session_id, project=None, cwd=None, transcript=None):
    record, _ = read(home, session_id)
    if record is not None and record['active']:
        validate(home, record, project, cwd, transcript)
        return record
    return None


def status(home, session_id):
    record = None
    try:
        record, _ = read(home, session_id)
        if record and record['active']:
            validate(home, record)
        return {'ok': True, 'bound': bool(record and record['active']), 'valid': True, 'binding': record}
    except (SafetyError, OSError, ValueError, KeyError, TypeError) as error:
        return {'ok': False, 'bound': record.get('active') if record else None, 'valid': False, 'error': str(error)}


def bind(home, project, session_id, transcript=None, enable_monitor=False, warning=None, critical=None, dry_run=False):
    from . import monitor
    root = project_root(project)
    rel = location(session_id)
    source = transcript or find_source(session_id)
    # The same order is used by hooks: session first, then project.
    with contextlib.ExitStack() as stack:
        if not dry_run:
            stack.enter_context(lock(home, lock_key(session_id)))
        old, expected = read(home, session_id)
        if old and old['active'] and old['project'] != str(root):
            raise SafetyError('Session belongs to a different project; unbind explicitly first')
        if not dry_run:
            stack.enter_context(lock(home, root))
        tree = stack.enter_context(Tree(root))
        m, _, _ = core.require(tree, home, writable=True)
        core.check_pending(home, root)
        with native_source(session_id, source) as (f, st, meta, header, path):
            native_cwd = project_root(meta['payload']['cwd'])
            with Tree(native_cwd):
                pass
            if root != native_cwd and native_cwd not in root.parents:
                raise SafetyError('Binding cannot expand access outside the native session directory')
            f.seek(st.st_size - 1)
            if f.read(1) != b'\n':
                raise SafetyError('Native transcript has an incomplete record; retry when idle')
            f.seek(max(0, st.st_size - 1024))
            anchor = digest(f.read(min(1024, st.st_size)))
            record = {'schema': 1, 'agent': 'codex', 'session_id': session_id, 'active': True,
                      'id': uuid.uuid4().hex, 'project': str(root), 'project_id': m['project_id'],
                      'session_cwd': str(native_cwd), 'start_cursor': st.st_size, 'start_anchor': anchor,
                      'bound_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                      'source': {'path': str(path), 'device': st.st_dev, 'inode': st.st_ino, 'header_sha256': header}}
        if old and old['active']:
            validate(home, old, root, transcript=str(path))
            record = old  # Idempotence preserves the original prospective boundary.
        data = monitor.load(home, m)
        key = digest(('codex:' + session_id).encode())
        prior = data['streams'].get(key)
        if prior and (prior['source'] != str(path) or prior['device'] != st.st_dev or
                      prior['inode'] != st.st_ino or prior['cursor'] > st.st_size):
            raise SafetyError('Existing discussion source changed; original cursor must be preserved')
        if (enable_monitor or data.get('settings', {}).get('enabled')) and prior is None and len(data['streams']) >= 8:
            raise SafetyError('Project already has 8 discussion sources; no source silently evicted')
        settings = dict(monitor.DEFAULTS, **data.get('settings', {}))
        previous = dict(settings)
        if warning is not None:
            settings['warning_percent'] = warning
        if critical is not None:
            settings['critical_percent'] = critical
        if not (0 < settings['warning_percent'] < settings['critical_percent'] <= 100):
            raise SafetyError('Require 0 < warning < critical <= 100')
        if enable_monitor and not settings['enabled']:
            settings.update(enabled=True, enabled_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
        changed = record != old
        monitor_changed = settings != previous
        if not dry_run and (changed or monitor_changed):
            with Transaction(tree, home, 'session-bind') as tx:
                if changed:
                    tx.put(rel, encode(record), expected, private=True)
                if monitor_changed:
                    data['settings'] = settings
                    tx.put(monitor.location(m), monitor.encode_state(data), data['_expected_sha256'], private=True)
        return {'changed': changed or monitor_changed if not dry_run else False, 'dry_run': dry_run,
                'would_bind': changed, 'would_configure_monitor': monitor_changed,
                'binding': record, 'monitor_enabled': settings['enabled'],
                'native_cwd_changed': False, 'native_permissions_changed': False}


def unbind(home, project, session_id, dry_run=False):
    rel = location(session_id)
    with contextlib.ExitStack() as stack:
        if not dry_run:
            stack.enter_context(lock(home, lock_key(session_id)))
        old, expected = read(home, session_id)
        if old is None:
            return {'changed': False, 'bound': False}
        # Lexical comparison only: a vanished/replaced project must remain unbindable.
        root = Path(os.path.abspath(os.path.expanduser(str(project))))
        if str(root) != old['project']:
            raise SafetyError('Unbind requires the exact currently bound --project')
        if not old['active']:
            return {'changed': False, 'bound': False}
        if not dry_run:
            stack.enter_context(lock(home, root))
            core.check_pending(home, root)
            core.check_pending(home, home.root)
            record = dict(old, active=False, unbound_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
            with Transaction(home, home, 'session-unbind') as tx:
                tx.put(rel, encode(record), expected, private=True)
        return {'changed': not dry_run, 'dry_run': dry_run, 'bound': dry_run, 'would_unbind': True,
                'project_memory_and_monitor_retained': True}
