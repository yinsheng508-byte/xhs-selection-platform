"""Small, truthful inspection payload. Reading it never controls an executor."""

import subprocess
import time
from datetime import datetime

RUNTIME = ('phase', 'stage', 'shard_id', 'task_id', 'attempt_id', 'generation', 'budget',
           'remaining_seconds', 'qualified_confirmed', 'qualified_local_pending', 'pending_count',
           'last_committed_at', 'last_committed_batch_key', 'last_receipt_id',
           'last_error', 'cleanup', 'resource_cleanup_ok', 'cleanup_error', 'resource_cleanup_error', 'cleanup_ok', 'device_blocked',
           'recovery', 'summary_source', 'progress', 'activity', 'pacing', 'timestamp', 'pid', 'stop_reason', 'output')


def compact(value):
    keys = ('campaign_id', 'database', 'device_id', 'phase', 'reason', 'index', 'qualified',
            'completed_batches', 'timestamp', 'pid', 'current', 'cooldown_until', 'wait_reason',
            'last_error', 'control_revision', 'source', 'child_active')
    result = {k: value.get(k) for k in keys}
    records = value.get('records', [])
    if records:
        result['last_task_status'] = records[-1].get('status')
        reports = records[-1].get('reports', [])
        if reports:
            result['last_result'] = {k: reports[-1].get(k) for k in RUNTIME if k in reports[-1]}
    result['next_action'] = {
        'preparing': 'wait_for_owner_start', 'collecting': 'continue_current_task',
        'completed': 'read_or_export', 'cancelled': 'read_or_export',
        'paused': 'resume_original_activity', 'cooling': 'wait_until_deadline',
        'needs_attention': 'inspect_original_task',
    }.get(value.get('phase'), 'inspect_original_task')
    result['task_count'] = len(value.get('task_ids', []))
    result['queue_size'] = len(value.get('keywords', []))
    runtime = value.get('runtime', {})
    result['runtime'] = {k: runtime.get(k) for k in RUNTIME if k in runtime}
    return result


def freshness(value, config_path, *, now=None):
    now = time.time() if now is None else now
    pid = value.get('pid')
    alive = False
    if pid:
        try:
            command = subprocess.run(['ps', '-p', str(pid), '-o', 'command='],
                                     capture_output=True, timeout=2, check=False).stdout
            alive = ((b'xhs_platform.mobile.goods.runner' in command or b'xhs-mobile-agent' in command) and
                     str(config_path).encode() in command)
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        age = max(0, now - datetime.fromisoformat(value['timestamp']).timestamp())
    except (KeyError, ValueError, TypeError):
        age = None
    active = value.get('phase') in {'preparing', 'collecting', 'cooling'}
    return {'owner_alive': alive, 'age_seconds': age,
            'needs_verification': active and (not alive or age is None or age > 15)}
