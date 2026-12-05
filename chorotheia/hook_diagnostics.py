"""Best-effort private Hook execution evidence, never a native trust assertion."""
import contextlib
import datetime
import json
from .guard import digest, encode


def location(manifest):
    return 'projects/' + manifest['project_id'] + '/hook-diagnostics.json'


def read(home, manifest):
    if home is None or not home.exists(location(manifest)):
        return {'events': {}, 'note': 'No recorded executions; native trust and delivery are unknown'}
    return json.loads(home.read(location(manifest), 128000))


def record(home, manifest, agent, event, session_id, state, snapshot=False, error=None):
    try:
        rel = location(manifest)
        old = home.read(rel, 128000) if home.exists(rel) else None
        data = json.loads(old) if old else {'events': {}}
        events = data['events']
        key = agent + ':' + event + ':' + (digest(session_id.encode())[:16] if isinstance(session_id, str) and len(session_id) <= 128 else 'unknown')
        if key not in events and len(events) >= 128:
            oldest = min(events, key=lambda k: events[k]['observed_at'])
            del events[oldest]
        events[key] = {'agent': agent, 'event': event, 'session_hash': key.rsplit(':', 1)[-1],
                       'state': state, 'observed_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                       'snapshot_written': snapshot, 'error_type': error,
                       'origin': 'hook command invocation; native delivery not authenticated'}
        home.write(rel, encode(data), digest(old) if old else None)
    except Exception:
        # Diagnostics never interrupt the Hook, and never contain payload data.
        pass


@contextlib.contextmanager
def observe(home, tree, manifest, agent, event, session_id):
    from . import core
    try:
        core.require(tree, home, writable=True)
        enabled = True
    except Exception:
        enabled = False
    try:
        old = json.loads(tree.read(manifest['paths']['checkpoint'])).get('id') if enabled else None
    except Exception:
        old = None
    if enabled:
        record(home, manifest, agent, event, session_id, 'entered')
    try:
        yield
    except Exception as exc:
        if enabled:
            record(home, manifest, agent, event, session_id, 'failed', error=type(exc).__name__)
        raise
    else:
        snapshot = False
        if enabled:
            try:
                cp = json.loads(tree.read(manifest['paths']['checkpoint']))
                snapshot = old is not None and cp.get('id') != old and cp.get('agent') == agent + ':' + event
            except Exception:
                pass
            record(home, manifest, agent, event, session_id, 'completed', snapshot=snapshot)
