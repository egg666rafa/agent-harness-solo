"""Port of AgentHarness v1.0-multi-agent-archive repair.py.

Program-observable repair accounting; novelty is not proof of task progress.

No action is retried here. Counts survive checkpoints and successful polling.
The global failure cap also bounds parameter churn and alternating error cycles.
"""
import hashlib
import json


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class RepairGuard:
    def __init__(self, repeat_limit=3, failure_limit=12, state=None):
        self.repeat_limit = repeat_limit
        self.failure_limit = failure_limit
        self.state = state if state is not None else {
            'failures': 0, 'attempts': {}, 'versions': {}, 'observations': [], 'last': None}

    def observe(self, name, arguments, result):
        try:
            args = json.loads(arguments)
        except (ValueError, TypeError):
            args = arguments
        data = result.get('data', {})
        if result.get('ok'):
            # Only actual content hashes, not "plan completed", establish a version.
            if isinstance(data, dict) and isinstance(data.get('path'), str) and isinstance(data.get('sha256'), str):
                self.state['versions'][data['path'].casefold()] = data['sha256']
            evidence = fingerprint([name, args, data])
            ignored = {'update_plan', 'respond_to_observation', 'ask_user',
                       'process_status', 'read_process_output', 'list_processes'}
            if name not in ignored and evidence not in self.state['observations']:
                self.state['observations'] = (self.state['observations'] + [evidence])[-64:]
                return {'new_observation': True, 'semantic_progress_verified': False}
            return None
        error = result.get('error', {})
        if error.get('action') != 'repair' or error.get('category') == 'availability':
            return None
        dependencies = {}
        if isinstance(args, dict):
            for key in ('path', 'source_path', 'output_path'):
                path = args.get(key)
                if isinstance(path, str):
                    dependencies[path.casefold()] = self.state['versions'].get(path.casefold())
        # Inventing different unavailable tool names is not a new usable strategy.
        identity = ['unadvertised_tool'] if error.get('code') == 'unknown_tool' else [name, args, dependencies]
        key = fingerprint([identity, error.get('code')])
        self.state['failures'] += 1
        count = self.state['attempts'].get(key, 0) + 1
        self.state['attempts'][key] = count
        stop = ('repeated_tool_errors' if count >= self.repeat_limit else
                'repair_attempt_budget' if self.state['failures'] >= self.failure_limit else None)
        decision = {'same_failure_count': count, 'repeat_limit': self.repeat_limit,
                    'repair_failures': self.state['failures'], 'failure_limit': self.failure_limit,
                    'strategy_changed': count == 1, 'semantic_progress_verified': False,
                    'decision': 'stop' if stop else 'model_decides_next_step', 'stop_reason': stop}
        self.state['last'] = decision
        return decision
