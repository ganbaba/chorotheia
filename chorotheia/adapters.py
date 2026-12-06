"""Capability-aware hook payload adapters; no native agent or network invocation."""
import json
import os
import sys
from pathlib import Path
import shlex
from .guard import Tree, SafetyError, lock
from .core import initialize, require, checkpoint
from .memory import git, restore

CAPABILITIES = {
    "codex": {"documented_events": ["SessionStart", "PreCompact", "PostCompact", "Stop", "UserPromptSubmit",
                                      "PostToolUse", "PreModelRequest", "PostModelRequest"],
              "source": "https://learn.chatgpt.com/docs/hooks", "runtime_verified": False,
              "activation": "Native hook trust review may be required; no trust bypass"},
    "antigravity": {"documented_events": ["SessionStart", "Stop"],
                    "unsupported_events": ["PreCompact", "PostCompact"],
                    "source": "https://antigravity.google/docs/hooks", "runtime_verified": False,
                    "fallback": "Global skill and explicit phase checkpoints before manual compaction"},
    "copilot": {"documented_events": ["sessionStart", "preCompact", "sessionEnd", "agentStop"],
                "source": "https://docs.github.com/en/copilot/reference/hooks-reference", "runtime_verified": False,
                "activation": "Shared Copilot harness config for CLI/VS Code; Local harness not assumed; native session still requires verification"},
}


def hook_configs(launcher):
    def command(agent, event):
        return shlex.quote(str(launcher)) + " hook --agent " + agent + " --event " + event
    codex = {"description": "Chorotheia local memory; runs only within initialized/eligible Git projects", "hooks": {}}
    for event in CAPABILITIES['codex']['documented_events']:
        codex["hooks"][event] = [{"hooks": [{"type": "command", "command": command("codex", event), "timeout": 30}]}]
    ag = {"chorotheia": {event: [{"type": "command", "command": command("antigravity", event), "timeout": 30}]
                          for event in ["SessionStart", "Stop"]}}
    cp = {"version": 1, "hooks": {event: [{"type": "command", "bash": command("copilot", event), "timeoutSec": 30}]
                                     for event in ["sessionStart", "preCompact", "sessionEnd", "agentStop"]}}
    return {"codex": codex, "antigravity": ag, "copilot": cp}


def run_hook(home, agent, event, payload):
    from . import sessions
    sid = payload.get('session_id')
    if agent == 'codex' and isinstance(sid, str):
        with lock(home, sessions.lock_key(sid)):
            return _run_hook(home, agent, event, payload)
    return _run_hook(home, agent, event, payload)


def _run_hook(home, agent, event, payload):
    if event not in CAPABILITIES[agent]["documented_events"]:
        raise SafetyError("Unsupported lifecycle event for this adapter")
    settings = {"auto_init": "git-project-session-start", "initial_budget": 2400}
    if home.exists("config.toml"):
        # This v1 config deliberately uses a small TOML subset compatible with 3.9.
        # Unknown metadata keys are ignored; supported values are JSON/TOML scalars.
        for line in home.read("config.toml").decode().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                if key.strip() in settings:
                    settings[key.strip()] = json.loads(value.strip())
    if settings["auto_init"] not in {"git-project-session-start", "off"}:
        raise SafetyError("Unsupported config auto_init value")
    # Tool inputs and hidden reasoning are never read. Native transcripts are
    # consumed only by the project-opted-in, path-restricted monitor below.
    raw = payload.get("cwd")
    if agent == "antigravity" and not raw:
        workspaces = payload.get("workspacePaths", [])
        if len(workspaces) == 1:
            raw = workspaces[0]
    if not isinstance(raw, str) or not os.path.isabs(raw):
        return {}
    path = Path(raw)
    binding = None
    if agent == 'codex' and isinstance(payload.get('session_id'), str):
        from . import sessions
        try:
            binding = sessions.active(home, payload['session_id'], cwd=raw,
                                      transcript=payload.get('transcript_path'))
        except (SafetyError, OSError, ValueError, KeyError, TypeError):
            text = ('Chorotheia session binding unavailable: run session status for this session; '
                    'no project was changed and native cwd routing was not used as fallback.\n')
            if event in {'SessionStart', 'PostCompact', 'UserPromptSubmit', 'PostToolUse'}:
                return {'systemMessage': text, 'hookSpecificOutput': {'hookEventName': event, 'additionalContext': text}}
            print(text, file=sys.stderr)
            return {}
        if binding:
            path = Path(binding['project'])
    if path == Path.home() or path == home.root or path == Path("/"):
        return {}
    top = git(path, "rev-parse", "--show-toplevel")
    if top and not binding:
        path = Path(os.fsdecode(top).strip())
    # Prevent initializing in a handoff control plane, global config or hidden store.
    if any(p.startswith(".") for p in path.parts[1:]) or path in [Path.home(), Path("/")]:
        return {}
    start = event in {"SessionStart", "sessionStart", "PostCompact"}
    with Tree(path) as tree, lock(home, path):
        from .bootstrap import discover
        m, _, _ = discover(tree)
        if not m:
            # Only Git projects auto-initialize. Non-Git folders require explicit init.
            # A payload is not authorization for arbitrary non-project directories.
            if start and top and event != "PostCompact" and settings["auto_init"] != "off":
                initialize(tree, home, capabilities=CAPABILITIES)
                m, _, _ = require(tree)
            else:
                return {}
        from .hook_diagnostics import observe
        with observe(home, tree, m, agent, event, payload.get('session_id')):
            from . import monitor
            route = ''
            if binding:
                route = ('Chorotheia explicit session project (path data): ' + json.dumps(str(path), ensure_ascii=False) + '\n'
                         'Use this absolute --project for memory commands. Native cwd/permissions are unchanged; preserve the current user request.\n')
                if len(route.encode()) > 800:
                    route = 'Chorotheia explicit project binding active; run session status --session-id ' + payload['session_id'] + ' for its absolute path. Native permissions unchanged.\n'
            budget = settings['initial_budget'] - len(route.encode())
            report = monitor.public(monitor.load(home, m))
            if report['enabled'] and agent == 'codex':
                require(tree, home, writable=True)
                transcript = payload.get('transcript_path') or (binding['source']['path'] if binding else None)
                if transcript:
                    try:
                        report = monitor.scan(home, m, path, payload.get('session_id'), transcript)
                    except (SafetyError, OSError, ValueError) as error:
                        # Failure capture must still work when the source was rotated
                        # or rejected. Never read an unsafe path to recover a summary.
                        report = monitor.source_failure(home, m, path, payload.get('session_id'), error)
                if event == 'PostModelRequest':
                    report = monitor.model_outcome(home, m, path, payload)
            warning = monitor.take_notice(home, m, path, event, report) if report['enabled'] else ''
            if agent == 'codex' and event == 'PostCompact':
                # Native PostCompact accepts common fields only. The native
                # SessionStart(source=compact) event reloads model context.
                return {'systemMessage': 'Chorotheia PostCompact completed; memory reload uses SessionStart after compaction.'}
            recovery_text = ''
            if agent == 'codex' and (start or event == 'UserPromptSubmit') and report.get('model_failure') and report['enabled']:
                from .recovery import entry
                try:
                    recovery_text = entry(home, m, tree, report, payload.get('session_id'),
                                          budget=budget // 2 if start else budget,
                                          force=start)
                except (SafetyError, OSError, ValueError):
                    recovery_text = ('Chorotheia recovery pending: checkpoint unavailable or changed. '
                                     'Inspect audit and preserve existing files; no recovery has been acknowledged.\n')
            if start:
                text = route + recovery_text + restore(tree, m, budget - len(recovery_text.encode()), report)["text"]
                if agent == "codex":
                    return {"hookSpecificOutput": {"hookEventName": "SessionStart" if event == "SessionStart" else "PostCompact", "additionalContext": text}}
                if agent == "antigravity":
                    return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}
                return {"additionalContext": text}
            if event in {'UserPromptSubmit', 'PostToolUse'}:
                if binding and event == 'UserPromptSubmit':
                    text = route + (recovery_text or restore(tree, m, budget, report)['text'])
                    return {'systemMessage': text, 'hookSpecificOutput': {'hookEventName': event, 'additionalContext': text}}
                if recovery_text:
                    # Recovery is a trusted procedure with untrusted evidence, not
                    # an execution block or automatic semantic acknowledgement.
                    return {'systemMessage': recovery_text,
                            'hookSpecificOutput': {'hookEventName': event, 'additionalContext': recovery_text}}
                if warning:
                    return {'systemMessage': route + warning, 'hookSpecificOutput': {'hookEventName': event, 'additionalContext': route + warning}}
                return {}
            if event == 'PreModelRequest' or (event == 'PostModelRequest' and payload.get('status') != 'failed'):
                if warning:
                    print(warning, file=sys.stderr)  # Diagnostic only: never claim model-context injection.
                if event != 'PreModelRequest' or report['quota']['state'] != 'exhausted':
                    return {}
            # Snapshot known notes; don't pretend the hook can see or summarize live reasoning.
            current = json.loads(tree.read(m["paths"]["checkpoint"]))
            checkpoint(tree, home, current.get("summary", "Unknown"),
                       next_steps=current.get("next_steps", []), decisions=current.get("decisions", []),
                       errors=current.get("errors", []), tests=current.get("tests", []), agent=agent + ":" + event,
                       snapshot=True)
            if event == 'PostModelRequest' and warning:
                print(warning, file=sys.stderr)
            if warning and event in {'PreCompact', 'Stop'}:
                return {'systemMessage': warning}
            return {}
