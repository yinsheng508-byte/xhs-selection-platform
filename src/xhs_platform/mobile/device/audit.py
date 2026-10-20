"""Opt-in stage metadata. Never logs action parameters or changes execution."""
import json
import os
import time

STAGES = frozenset({
    'rpc.send', 'rpc.received', 'rpc.dispatch', 'rpc.return', 'rpc.error',
    'executor.stop', 'observe.current', 'observe.size', 'observe.rotation',
    'observe.hierarchy', 'observe.after', 'validate.current', 'validate.size',
    'validate.hierarchy', 'validate.done', 'swipe.enter', 'swipe.return',
    'adb.swipe.enter', 'adb.swipe.return', 'adb.back.enter', 'adb.back.return', 'jsonrpc.enter', 'jsonrpc.return', 'jsonrpc.error', 'driver.error',
})
METHODS = frozenset({'deviceInfo', 'dumpWindowHierarchy', 'swipe', 'click',
                     'pressKey', 'setText', 'clearTextField'})
OPS = frozenset({'observe', 'probe', 'app.stop', 'app.launch', 'app.open', 'app.foreground', 'app.background',
                  'app.tap', 'app.input', 'app.swipe', 'app.back', 'popup.dismiss',
                  'app.shop', 'app.goods', 'clipboard.read'})


def stage(name, *, rpc_id=None, op=None, method=None, left=None, code=None, exception=None):
    path = os.environ.get('XHS_MOBILE_STAGE_AUDIT')
    if not path or not isinstance(name, str) or name not in STAGES:
        return
    value = {'stage': name, 'pid': os.getpid(), 'monotonic': time.monotonic()}
    if isinstance(rpc_id, str) and len(rpc_id) == 32 and all(c in '0123456789abcdef' for c in rpc_id):
        value['rpc_id'] = rpc_id
    if isinstance(op, str) and op in OPS:
        value['op'] = op
    if method is not None:
        value['method'] = method if isinstance(method, str) and method in METHODS else 'other'
    if type(left) in (int, float):
        value['remaining_seconds'] = max(0, left)
    for key, item in (('code', code), ('exception', exception)):
        if isinstance(item, str) and len(item) <= 80 and item.replace('_', '').isalnum():
            value[key] = item
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, 'a') as stream:
            stream.write(json.dumps(value) + '\n')
    except OSError:
        pass
