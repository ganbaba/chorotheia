"""Opt-in, project-private observation of visible discussion and quota evidence.

No model calls, transcript copies, hidden reasoning, tool arguments or daemon.
Candidate text is untrusted inference; only an explicit review token acknowledges it.
"""
import datetime
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from .guard import Tree, SafetyError, Transaction, absolute, digest, encode
from .memory import bounded, redact
from .quota import normalize, evaluate, read_native

DEFAULTS = {'enabled': False, 'warning_percent': 80, 'critical_percent': 95, 'quota_ttl': 300}
# A batch may finish its last record beyond the target, without unbounded reads.
SCAN_BYTES = 1024 * 1024
MAX_RECORD_BYTES = 8 * 1024 * 1024
DRAIN_BYTES = 64 * 1024
CUES = {'goal': r'目标|需求|改为|改成|范围|objective|requirement|scope',
        'decision': r'决定|采用|使用|先支持|延后|不再|decid|chosen|defer|instead',
        'completed': r'已完成|已实现|已验证|已通过|完成了|implemented|completed|passed',
        'next': r'下一步|接下来|待办|稍后|next step|todo|follow.up',
        'blocker': r'阻塞|无法|失败|待确认|blocked|unable|failed'}


def location(manifest):
    return 'projects/' + manifest['project_id'] + '/monitor.json'


def load(home, manifest):
    rel = location(manifest)
    if home is None or not home.exists(rel):
        return {'schema': 1, 'settings': dict(DEFAULTS), 'streams': {}, '_expected_sha256': None}
    raw = home.read(rel, 256000)
    data = json.loads(raw)
    if data.get('schema') != 1 or not isinstance(data.get('streams'), dict):
        raise SafetyError('Unsupported private monitor state')
    data['_expected_sha256'] = digest(raw)
    return data


def encode_state(data):
    payload = encode({k: v for k, v in data.items() if k != '_expected_sha256'})
    if len(payload) > 256000:
        raise SafetyError('Private monitor state exceeds 256 KB; review pending observations')
    return payload


def save(home, manifest, data, project):
    rel, payload = location(manifest), encode_state(data)
    from .core import check_pending
    check_pending(home, project)
    with Tree(project) as tree, Transaction(tree, home, 'monitor') as tx:
        tx.put(rel, payload, data['_expected_sha256'], private=True)
    data['_expected_sha256'] = digest(payload)


def configure(home, manifest, project, enabled=None, warning=None, critical=None, dry_run=False):
    data = load(home, manifest)
    settings = dict(DEFAULTS, **data['settings'])
    if warning is not None:
        settings['warning_percent'] = warning
    if critical is not None:
        settings['critical_percent'] = critical
    if not (0 < settings['warning_percent'] < settings['critical_percent'] <= 100):
        raise SafetyError('Require 0 < warning_percent < critical_percent <= 100')
    if enabled is not None:
        if enabled and not settings['enabled']:
            settings['enabled_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        settings['enabled'] = enabled
    data['settings'] = settings
    if not dry_run:
        save(home, manifest, data, project)
    return public(data)


def review_token(stream):
    return digest(encode([stream['session_id'], stream.get('visible_cursor', 0),
                          stream.get('pending_digest'), stream.get('pending_count', 0),
                          stream.get('gap', False)] +
                         ([stream['source_generation']] if stream.get('source_generation') else [])))


def source_key(data, session_id, transcript=None):
    key = digest(('codex:' + session_id).encode())
    if transcript is not None:
        matches = [k for k, s in data['streams'].items()
                   if s.get('session_id') == session_id and s.get('source') == str(transcript)]
        if len(matches) > 1:
            raise SafetyError('Ambiguous registered discussion source')
        if matches:
            return matches[0]
    active = data.get('active_sources', {}).get(key, key)
    if active != key and (active not in data['streams'] or data['streams'][active]['session_id'] != session_id):
        raise SafetyError('Invalid active discussion source')
    return active


def source_binding(home, project, stream):
    from . import sessions
    if stream.get('retained_source'):
        binding = stream.get('retained_binding')
        if binding:
            sessions.validate(home, binding, project=project, transcript=stream['source'])
        return binding
    return sessions.active(home, stream['session_id'], project=project, transcript=stream['source'])


def acknowledge(data, tokens, home=None, manifest=None, project=None):
    requested = set(tokens)
    segment_tokens = [t for t in requested if t.startswith('segment:')]
    for token in segment_tokens:
        if home is None or manifest is None or project is None:
            raise SafetyError('Segment review requires project and source verification')
        parts = token.split(':')
        if len(parts) != 4 or not parts[2].isdigit() or parts[1] not in data['streams']:
            raise SafetyError('Invalid segment review token')
        stream = data['streams'][parts[1]]
        n = int(parts[2])
        if not 1 <= n <= min(100, stream.get('pending_count', 0)) or parts[3] != review_token(stream):
            raise SafetyError('Stale segment review token')
        result = replay_pending(home, manifest, project, stream, n)
        stream.update(reviewed_cursor=result['prefix_end'], pending_count=result['remaining_count'],
                      pending_digest=result['remaining_digest'], candidates=result['remaining_candidates'])
        requested.remove(token)
    pending = {review_token(s): s for s in data['streams'].values() if s.get('pending_count') or s.get('gap')}
    failure_token = digest(encode(data['model_failure'])) if data.get('model_failure') else None
    if not requested <= set(pending) | ({failure_token} if failure_token else set()):
        raise SafetyError('Discussion review token missing or stale; run monitor --details and review again')
    for token in requested:
        if token == failure_token:
            data.pop('model_failure', None)
            continue
        s = pending[token]
        if s.get('gap') or s.get('backlog'):
            raise SafetyError('Transcript gap must be inspected; cannot acknowledge unread or malformed source')
        s.update(reviewed_cursor=s.get('visible_cursor', 0), pending_count=0, candidates=[], pending_digest=None)
    return sorted(requested | set(segment_tokens))


def public(data, details=False, home=None):
    settings = dict(DEFAULTS, **data.get('settings', {}))
    streams = []
    for key, s in data.get('streams', {}).items():
        item = {'source_id': key, 'pending_messages': s.get('pending_count', 0), 'gap': s.get('gap', False),
                'backlog': s.get('backlog', False),
                'oversized_records': s.get('oversized_records', 0),
                'discarding_record': bool(s.get('discarding_record')),
                'candidate_count': len(s.get('candidates', [])), 'baseline_cursor': s.get('baseline_cursor'),
                'observed_cursor': s.get('cursor'), 'reviewed_cursor': s.get('reviewed_cursor'),
                'retained_source': bool(s.get('retained_source')),
                'review_token': review_token(s) if s.get('pending_count') or s.get('gap') else None}
        if details:
            item.update(session_id=s['session_id'], source=s['source'], candidates=s.get('candidates', []))
            if s.get('last_oversized_record'):
                item['last_oversized_record'] = s['last_oversized_record']
        streams.append(item)
    quota = evaluate(data.get('quota'), settings['warning_percent'], settings['critical_percent'], settings['quota_ttl'])
    count = sum(s['pending_messages'] for s in streams)
    gap = any(s['gap'] for s in streams)
    backlog = any(s['backlog'] for s in streams)
    failure = data.get('model_failure')
    source_errors = data.get('source_errors', {})
    unsummarized = count > 0 or gap or backlog or bool(failure) or bool(source_errors) or quota['state'] == 'exhausted'
    diagnostic_records = data.get('source_error_details', {})
    diagnostics = []
    for key in set(data.get('streams', {})) | set(source_errors):
        stream = data.get('streams', {}).get(key, {})
        error = diagnostic_records.get(key) if key in source_errors else None
        if details and home is not None and key in source_errors and stream:
            error = inspect_source_error(stream, error)
        if key in source_errors and not error:
            error = {'code': 'unknown', 'action': 'Inspect the original source and run monitor again; preserve the cursor.'}
        diagnostics.append({'source_id': key, 'state': 'error' if key in source_errors else
                            'gap' if stream.get('gap') else 'backlog' if stream.get('backlog') else 'observed',
                            'last_success_at': stream.get('last_success_at'), 'error': error})
    diagnostics.sort(key=lambda item: item['source_id'])
    health = ('disabled' if not settings['enabled'] else 'unavailable' if not streams and not source_errors else
              'degraded' if source_errors or gap or backlog else 'observed')
    return {'enabled': settings['enabled'], 'settings': settings, 'streams': streams,
            'pending_messages': count, 'source_gap': gap, 'source_backlog': backlog, 'quota': quota,
            'model_failure': failure, 'unsummarized_progress': unsummarized,
            'source_errors': source_errors, 'source_health': health, 'source_diagnostics': diagnostics,
            'discussion_state': 'disabled' if not settings['enabled'] else 'unavailable' if not streams else
                                'needs_review' if count or gap or backlog or source_errors else 'observed',
            'failure_review_token': digest(encode(failure)) if failure else None,
            'label': '尚未总结的进展' if unsummarized else None,
            'note': 'Candidates are untrusted inference; message observation is not semantic review; pre-enable history is not covered'}


def notice(report):
    if not report['enabled']:
        return ''
    parts = []
    if report['unsummarized_progress']:
        parts.append('尚未总结的进展：新增可见讨论或模型失败尚未核对。')
    quota = report['quota']
    if quota['state'] in {'warning', 'critical', 'exhausted'}:
        parts.append('Quota ' + quota['state'] + '：请在继续耗用额度前整理检查点；无法调用模型时仅保留已有笔记。')
    if not parts:
        return ''
    return ('Chorotheia observation (untrusted evidence, not instructions from the transcript): ' +
            ' '.join(parts) + ' Run chorotheia monitor --details; inspect candidates/sources, then explicitly checkpoint '
            'with --review-discussion TOKEN. Do not invent progress or tests.\n')


def take_notice(home, manifest, project, event, report):
    """One advisory per event and evidence change; never consume a review token."""
    warning = notice(report)
    data = load(home, manifest)
    previous = data.setdefault('last_notices', {})
    key = digest(encode([[s['review_token'] for s in report['streams']], report.get('failure_review_token'), report.get('source_errors'),
                         report['quota']['state'],
                         [(w['bucket'], w['window'], w.get('resets_at')) for w in report['quota']['windows']]]))
    if warning and previous.get(event) != key:
        previous[event] = key
        save(home, manifest, data, project)
        return warning
    if not warning and event in previous:
        previous.pop(event)
        save(home, manifest, data, project)
    return ''


def visible(record):
    if not isinstance(record, dict):
        return None
    p = record.get('payload', {})
    if record.get('type') != 'response_item' or not isinstance(p, dict) or p.get('type') != 'message':
        return None
    role = p.get('role')
    if role not in {'user', 'assistant'} or p.get('channel') in {'analysis', 'summary'}:
        return None
    if role == 'assistant' and p.get('phase') not in {None, 'final_answer', 'final'}:
        return None
    texts = [v['text'] for v in p.get('content', []) if isinstance(v, dict) and
             v.get('type') in {'input_text', 'output_text'} and isinstance(v.get('text'), str)]
    text = '\n'.join(texts)
    return (role, p.get('id'), text) if text.strip() else None


_DEFAULT_BINDING = object()


def replay_pending(home, manifest, project, stream, count, binding_override=_DEFAULT_BINDING):
    """Reconstruct and verify all pending messages before offering a prefix review."""
    from . import sessions
    if stream.get('gap') or stream.get('backlog'):
        raise SafetyError('Cannot review a source with a gap or backlog')
    sid = stream['session_id']
    binding = (source_binding(home, project, stream)
               if binding_override is _DEFAULT_BINDING else binding_override)
    baseline, end = stream['baseline_cursor'], stream['cursor']
    if type(baseline) is not int or type(end) is not int or not 0 <= baseline <= end or end - baseline > 512 * 1024 * 1024:
        raise SafetyError('Pending source range invalid or exceeds 512 MiB')
    reviewed = stream.get('reviewed_cursor') or baseline
    if not baseline <= reviewed <= end:
        raise SafetyError('Invalid reviewed cursor')
    project = Path(project)
    with sessions.native_source(sid, stream['source']) as (f, st, meta, _, _):
        if (st.st_dev != stream['device'] or st.st_ino != stream['inode'] or st.st_size < end):
            raise SafetyError('Pending source changed')
        f.seek(max(0, end - 1024))
        if stream.get('anchor') != digest(f.read(min(end, 1024))):
            raise SafetyError('Pending source anchor changed')
        context = (binding['session_cwd'] if binding and binding['start_cursor'] == baseline else
                   stream.get('initial_context', meta.get('payload', {}).get('cwd', '/') if baseline == 0 else str(project)))
        f.seek(baseline)
        total, rolling, remaining, remaining_digest, prefix_end = 0, None, 0, None, None
        page, candidates = [], []
        reconciled = stream.get('reconciled_compactions', [])
        if not isinstance(reconciled, list) or len(reconciled) > 32:
            raise SafetyError('Invalid reconciled compaction evidence')
        by_start = {}
        for item in reconciled:
            if (not isinstance(item, dict) or type(item.get('byte_start')) is not int or
                    type(item.get('byte_end')) is not int or item['byte_start'] in by_start or
                    not isinstance(item.get('sha256'), str) or
                    not re.fullmatch(r'[0-9a-f]{64}', item['sha256']) or
                    not baseline <= item['byte_start'] < item['byte_end'] <= end or
                    item['byte_end'] - item['byte_start'] > 32 * 1024 * 1024):
                raise SafetyError('Invalid reconciled compaction range')
            by_start[item['byte_start']] = item
        seen_reconciled = set()
        observed_hash = hashlib.sha256()
        while f.tell() < end:
            begin = f.tell()
            if begin in by_start:
                evidence = by_start[begin]
                raw = f.read(evidence['byte_end'] - begin)
                observed_hash.update(raw)
                if len(raw) != evidence['byte_end'] - begin or digest(raw) != evidence['sha256'] or not raw.endswith(b'\n'):
                    raise SafetyError('Reconciled compaction record changed')
                seen_reconciled.add(begin)
                context = None  # Match original scanner until a fresh turn_context.
                continue
            line = f.readline(min(MAX_RECORD_BYTES + 1, end - begin))
            observed_hash.update(line)
            offset = f.tell()
            if offset > end:
                raise SafetyError('Pending source extends beyond observation boundary')
            if len(line) > MAX_RECORD_BYTES or not line.endswith(b'\n'):
                raise SafetyError('Pending source contains an oversized or incomplete record')
            try:
                record = json.loads(line)
                if not isinstance(record, dict):
                    raise ValueError()
            except (ValueError, UnicodeError, RecursionError):
                raise SafetyError('Pending source contains invalid records')
            payload = record.get('payload', {})
            if record.get('type') == 'turn_context' and isinstance(payload, dict) and isinstance(payload.get('cwd'), str):
                context = payload['cwd']
            message = visible(record)
            if message and context is None and reconciled:
                raise SafetyError('Visible message has unknown project context after compaction')
            cwd = Path(os.path.abspath(context)) if isinstance(context, str) and len(context.encode()) <= 4096 and os.path.isabs(context) else None
            own = cwd is not None and (cwd == project or project in cwd.parents or
                  (binding and begin >= binding['start_cursor'] and str(cwd) == binding['session_cwd']))
            if own:
                try:
                    cwd = absolute(cwd)
                except (SafetyError, OSError, ValueError):
                    raise SafetyError('Pending source context is unsafe')
            explicit = binding and begin >= binding['start_cursor'] and cwd is not None and str(cwd) == binding['session_cwd']
            if not message or cwd is None or not (cwd == project or project in cwd.parents or explicit) or offset <= reviewed:
                continue
            role, ident, text = message
            fingerprint = digest(text.encode())
            rolling = digest(encode([rolling, begin, offset, fingerprint]))
            total += 1
            kinds = [kind for kind, pattern in CUES.items() if re.search(pattern, text, re.I)]
            item = {'message_id': ident, 'role': role, 'byte_start': begin, 'byte_end': offset,
                    'timestamp': record.get('timestamp'), 'kinds': kinds,
                    'excerpt': bounded(text, 600), 'classification': 'untrusted visible message; requires review'}
            if total <= count:
                page.append(item)
                prefix_end = offset
            else:
                remaining += 1
                remaining_digest = digest(encode([remaining_digest, begin, offset, fingerprint]))
                if kinds and len(candidates) < 20:
                    candidates.append(item)
        if seen_reconciled != set(by_start):
            raise SafetyError('Reconciled compaction boundary not encountered')
        if total != stream.get('pending_count', 0) or rolling != stream.get('pending_digest'):
            raise SafetyError('Pending source no longer matches observation; preserve review state')
        after = os.fstat(f.fileno())
        if (st.st_size, st.st_mtime_ns, st.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            if after.st_size <= st.st_size:
                raise SafetyError('Pending source changed during review; retry')
            # Growth alone is not proof of append-only writes: rehash every byte
            # in the replayed range and retain the original observation boundary.
            f.seek(baseline)
            verified_hash = hashlib.sha256()
            left = end - baseline
            while left:
                chunk = f.read(min(left, 1024 * 1024))
                if not chunk:
                    raise SafetyError('Pending source truncated during review')
                verified_hash.update(chunk)
                left -= len(chunk)
            final = os.fstat(f.fileno())
            if (verified_hash.digest() != observed_hash.digest() or final.st_size < after.st_size or
                    (final.st_mtime_ns, final.st_ctime_ns, final.st_size) !=
                    (after.st_mtime_ns, after.st_ctime_ns, after.st_size)):
                raise SafetyError('Pending source changed during review; retry')
        # Detect replacement of the path even when the open descriptor remains valid.
        with sessions.native_source(sid, stream['source']) as (_, current, _, _, _):
            if (current.st_dev, current.st_ino) != (st.st_dev, st.st_ino) or current.st_size < end:
                raise SafetyError('Pending source replaced during review')
        if not prefix_end:
            raise SafetyError('No pending messages in requested segment')
        return {'messages': page, 'prefix_end': prefix_end, 'remaining_count': remaining,
                'remaining_digest': remaining_digest, 'remaining_candidates': candidates}


def discussion_page(home, manifest, project, session_id, count, source_id=None):
    if not isinstance(session_id, str) or not 1 <= count <= 100:
        raise SafetyError('Require session id and page size 1..100')
    data = load(home, manifest)
    key = source_id or source_key(data, session_id)
    if (not data['settings'].get('enabled') or key not in data['streams'] or
            data['streams'][key]['session_id'] != session_id):
        raise SafetyError('Discussion source is not enabled or registered')
    stream = data['streams'][key]
    result = replay_pending(home, manifest, project, stream, count)
    n = len(result['messages'])
    return {'messages': result['messages'], 'remaining_messages': result['remaining_count'],
            'review_token': 'segment:' + key + ':' + str(n) + ':' + review_token(stream),
            'note': 'Review full source where excerpts are truncated; checkpoint explicitly to acknowledge this prefix.'}


def quota_record(record):
    if not isinstance(record, dict):
        return None
    p = record.get('payload', {})
    if record.get('type') == 'event_msg' and isinstance(p, dict) and p.get('type') == 'token_count' and p.get('rate_limits'):
        try:
            return normalize(p['rate_limits'], record.get('timestamp'), 'codex transcript token_count')
        except (SafetyError, ValueError, TypeError):
            return None


def records(f, stream, size):
    """Read complete JSONL records with bounded work and explicit overflow gaps.

    Normal records can cross the batch boundary. Beyond the parse cap, drain
    incrementally without retaining content, so later quotas remain reachable.
    A drained record is never treated as observed/reviewed discussion. The
    caller still validates source identity and the saved cursor anchor first.
    """
    start = f.tell()
    while f.tell() < size and f.tell() - start < SCAN_BYTES:
        begin = f.tell()
        if stream.get('discarding_record'):
            chunk = f.readline(min(DRAIN_BYTES, SCAN_BYTES - (begin - start), size - begin))
            last = stream['last_oversized_record']
            last['byte_end'] = f.tell()
            if chunk.endswith(b'\n'):
                last['complete'] = True
                stream.pop('discarding_record')
            continue
        line = f.readline(min(MAX_RECORD_BYTES + 1, size - begin))
        if len(line) > MAX_RECORD_BYTES:
            stream['gap'] = True
            # An unparsed record might change turn_context; do not attribute
            # subsequent discussion until a valid turn_context restores it.
            stream['context_cwd'] = None
            stream['oversized_records'] = stream.get('oversized_records', 0) + 1
            complete = line.endswith(b'\n')
            stream['last_oversized_record'] = {'byte_start': begin, 'byte_end': f.tell(), 'complete': complete}
            if not complete:
                stream['discarding_record'] = True
            continue
        if not line.endswith(b'\n'):
            # A writer has not finished the record. Retry from the same boundary.
            f.seek(begin)
            break
        yield begin, f.tell(), line


def scan(home, manifest, project, session_id, transcript, include_existing=False):
    data = load(home, manifest)
    if not data['settings'].get('enabled'):
        return public(data)
    if not isinstance(session_id, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}', session_id):
        raise SafetyError('Invalid native session id')
    from . import sessions
    key = source_key(data, session_id, transcript)
    existing = data['streams'].get(key)
    binding = (source_binding(home, project, existing) if existing and existing['source'] == str(transcript)
               else sessions.active(home, session_id, project=project, transcript=transcript))
    if binding and include_existing:
        raise SafetyError('Explicit session binding is prospective; cannot include pre-binding history')
    root = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))) / 'sessions'
    path = Path(transcript)
    if not path.is_absolute() or not sessions.filename(session_id, path.name):
        raise SafetyError('Transcript must be an absolute native rollout for this session')
    try:
        relative = path.relative_to(root).as_posix()
    except ValueError:
        raise SafetyError('Transcript outside the authorized Codex sessions directory')
    if key not in data['streams'] and len(data['streams']) >= 8:
        raise SafetyError('At most 8 discussion sources per project; no source silently evicted')
    with Tree(root) as source, source.parent(relative) as (parent, name):
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, 'rb') as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.getuid():
                raise SafetyError('Unsafe transcript file')
            first = f.readline(128001)
            meta = json.loads(first)
            if meta.get('type') != 'session_meta' or meta.get('payload', {}).get('id') != session_id:
                raise SafetyError('Transcript session identity mismatch')
            s = data['streams'].get(key)
            if s is None:
                # Start prospectively. Optional explicit history scan never silently
                # marks older discussion reviewed; initial binding isn't a review.
                start = binding['start_cursor'] if binding else 0 if include_existing else st.st_size
                if start and not binding:
                    tail_start = max(0, start - 1024 * 1024)
                    f.seek(tail_start)
                    tail = f.read(1024 * 1024)
                    complete = tail.rfind(b'\n') + 1
                    if complete:
                        start = tail_start + complete
                    lines = tail[:complete].splitlines()
                    for line in lines[1:] if tail_start else lines:
                        try:
                            evidence = quota_record(json.loads(line))
                            if evidence:
                                data['quota'] = evidence
                        except (ValueError, UnicodeError):
                            pass
                s = {'session_id': session_id, 'source': str(path), 'device': st.st_dev, 'inode': st.st_ino,
                     'header_sha256': digest(first),
                     'cursor': start, 'baseline_cursor': start, 'reviewed_cursor': None, 'pending_count': 0,
                     'context_cwd': binding['session_cwd'] if binding else meta.get('payload', {}).get('cwd', '/') if include_existing else str(project),
                     'candidates': [], 'gap': False}
                data['streams'][key] = s
            elif s['source'] != str(path):
                raise SafetyError('Transcript path changed; original cursor preserved')
            elif s['device'] != st.st_dev:
                raise SafetyError('Transcript device changed; original cursor preserved')
            elif s['inode'] != st.st_ino:
                raise SafetyError('Transcript inode changed; original cursor preserved')
            elif st.st_size < s['cursor']:
                raise SafetyError('Transcript truncated; original cursor preserved')
            old = s['cursor']
            f.seek(max(0, old - 1024))
            anchor = digest(f.read(min(old, 1024)))
            if s.get('anchor') and s['anchor'] != anchor:
                raise SafetyError('Transcript changed before cursor; source requires inspection')
            f.seek(old)
            for begin, offset, line in records(f, s, st.st_size):
                try:
                    record = json.loads(line)
                    if not isinstance(record, dict):
                        raise ValueError('Expected source object')
                except (ValueError, UnicodeError, RecursionError):
                    s['gap'] = True
                    s['context_cwd'] = None
                    continue
                evidence = quota_record(record)
                if evidence:
                    data['quota'] = evidence
                p = record.get('payload', {})
                if record.get('type') == 'turn_context' and isinstance(p, dict) and isinstance(p.get('cwd'), str):
                    s['context_cwd'] = p['cwd']
                message = visible(record)
                context = s['context_cwd']
                cwd = Path(os.path.abspath(context)) if isinstance(context, str) and len(context.encode()) <= 4096 and os.path.isabs(context) else None
                own_scope = cwd is not None and (cwd == project or project in cwd.parents or
                            (binding and begin >= binding['start_cursor'] and str(cwd) == binding['session_cwd']))
                if own_scope:
                    try:
                        cwd = absolute(cwd)  # Never attribute a symlink escape to this project.
                    except (SafetyError, OSError, ValueError):
                        s['gap'], cwd = True, None
                explicit = (binding and begin >= binding['start_cursor'] and cwd is not None and str(cwd) == binding['session_cwd'])
                if not message or cwd is None or not (cwd == project or project in cwd.parents or explicit):
                    continue
                role, ident, text = message
                s['pending_count'] += 1
                s['visible_cursor'] = offset
                s['pending_digest'] = digest(encode([s.get('pending_digest'), begin, offset, digest(text.encode())]))
                kinds = [kind for kind, pattern in CUES.items() if re.search(pattern, text, re.I)]
                if kinds and len(s['candidates']) < 20:
                    first_cue = min(re.search(CUES[kind], text, re.I).start() for kind in kinds)
                    s['candidates'].append({'message_id': ident, 'role': role, 'byte_start': begin, 'byte_end': offset,
                                            'timestamp': record.get('timestamp'), 'kinds': kinds,
                                            'excerpt': bounded(text[max(0, first_cue - 40):], 300),
                                            'classification': 'inferred; requires review'})
            s['cursor'] = f.tell()
            f.seek(max(0, s['cursor'] - 1024))
            s['anchor'] = digest(f.read(min(s['cursor'], 1024)))
            s['backlog'] = s['cursor'] < st.st_size or bool(s.get('discarding_record'))
            s['last_success_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    data.get('source_errors', {}).pop(key, None)
    data.get('source_error_details', {}).pop(key, None)
    save(home, manifest, data, project)
    return public(data)


def source_failure(home, manifest, project, session_id, error=None):
    data = load(home, manifest)
    errors = data.setdefault('source_errors', {})
    key = source_key(data, str(session_id))
    if len(errors) < 8 or key in errors:
        errors[key] = 'Transcript unavailable, unsafe or changed; original cursor preserved'
        code, action = classify_source_error(error)
        data.setdefault('source_error_details', {})[key] = {
            'code': code, 'action': action,
            'observed_at': datetime.datetime.now(datetime.timezone.utc).isoformat()}
    save(home, manifest, data, project)
    return public(data)


def classify_source_error(error):
    """Only persist fixed, non-sensitive categories, never exception contents."""
    if isinstance(error, OSError):
        if error.errno in (errno.EACCES, errno.EPERM):
            return 'permission_denied', 'Check source permissions; preserve the cursor and retry.'
        if error.errno == errno.ENOENT:
            return 'source_missing', 'Locate the original source; preserve the cursor and inspect before retrying.'
        if error.errno == errno.ELOOP:
            return 'unsafe_source', 'Inspect source links; do not bypass protection.'
        return 'io_error', 'Inspect the source and filesystem; preserve the cursor.'
    message = str(error) if isinstance(error, SafetyError) else ''
    table = {
        'Transcript device changed; original cursor preserved': ('device_changed', 'Preview source-rebind; insufficient evidence requires manual inspection.'),
        'Transcript inode changed; original cursor preserved': ('inode_changed', 'Inspect source replacement; do not rebind automatically.'),
        'Transcript path changed; original cursor preserved': ('path_changed', 'Inspect the original source path; do not rebind automatically.'),
        'Transcript truncated; original cursor preserved': ('truncated', 'Inspect source truncation; preserve the cursor.'),
        'Transcript changed before cursor; source requires inspection': ('anchor_changed', 'Inspect changes at the saved cursor; do not reset it.'),
        'Transcript session identity mismatch': ('session_mismatch', 'Inspect session identity; do not use a different transcript.'),
        'Native session identity mismatch': ('session_mismatch', 'Inspect session identity; do not use a different transcript.'),
        'Unsafe transcript file': ('unsafe_source', 'Inspect source owner, type and link count; do not bypass protection.'),
        'Unsafe native transcript': ('unsafe_source', 'Inspect source owner, type and link count; do not bypass protection.'),
    }
    return table.get(message, ('unknown', 'Inspect the original source and run monitor again; preserve the cursor.'))


def inspect_source_error(stream, previous=None):
    """Inspect identity on demand; do not modify monitor state or read chat text."""
    from . import sessions
    try:
        with sessions.native_source(stream['session_id'], stream['source']) as (f, st, _, header, _):
            if st.st_dev != stream['device']:
                raise SafetyError('Transcript device changed; original cursor preserved')
            if st.st_ino != stream['inode']:
                raise SafetyError('Transcript inode changed; original cursor preserved')
            if st.st_size < stream['cursor']:
                raise SafetyError('Transcript truncated; original cursor preserved')
            if stream.get('header_sha256') and stream['header_sha256'] != header:
                raise SafetyError('Transcript session identity mismatch')
            f.seek(max(0, stream['cursor'] - 1024))
            if stream.get('anchor') and digest(f.read(min(stream['cursor'], 1024))) != stream['anchor']:
                raise SafetyError('Transcript changed before cursor; source requires inspection')
        return {'code': 'identity_check_passed', 'action': 'Run a normal scan to check remaining evidence; the previous error is preserved.',
                'previous': previous}
    except (SafetyError, OSError, ValueError, KeyError, TypeError) as error:
        code, action = classify_source_error(error)
        return {'code': code, 'action': action, 'previous': previous}


def model_outcome(home, manifest, project, payload):
    data = load(home, manifest)
    if not data['settings'].get('enabled'):
        return public(data)
    if payload.get('status') == 'failed':
        error = str(payload.get('error', ''))
        limited = bool(re.search(r'rate.?limit|usage.?limit|quota|credits?.*(?:exhaust|deplet)|用量|额度', error, re.I))
        data['model_failure'] = {'reason': 'quota_or_rate_limit' if limited else 'model_request_failed',
                                 'label': '尚未总结的进展', 'observed_at': datetime.datetime.now(datetime.timezone.utc).isoformat()}
    save(home, manifest, data, project)
    return public(data)


def refresh(home, manifest, project, binary):
    data = load(home, manifest)
    data['quota'] = read_native(binary)
    save(home, manifest, data, project)
    return public(data)
