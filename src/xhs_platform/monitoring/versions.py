"""One small atomic pointer, frozen once per HTTP request/report."""
import json
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from uuid import uuid4

from xhs_platform.contracts.core import CoreError

DEFAULT_VERSION='monitor-growth-v2'
_frozen=ContextVar('monitor_growth_version',default=None)


def active_version(root=None):
    if _frozen.get() is not None:return _frozen.get()
    path=Path(root or os.environ.get('XHS_MONITOR_DATA_ROOT','data'))/'monitor/growth-version.json'
    try:value=json.loads(path.read_text())['version']
    except FileNotFoundError:value=os.environ.get('XHS_GROWTH_DEFAULT_VERSION',DEFAULT_VERSION)
    except (ValueError,KeyError,OSError) as exc:raise CoreError('GROWTH_VERSION_INVALID','technical') from exc
    if not isinstance(value,str) or not re.fullmatch(r'monitor-growth-v[0-9]+(?:-[A-Za-z0-9_-]+)?',value):
        raise CoreError('GROWTH_VERSION_INVALID','technical')
    return value


@contextmanager
def using_version(version=None,*,root=None):
    token=_frozen.set(version or active_version(root))
    try:yield _frozen.get()
    finally:_frozen.reset(token)


def activate(root,version,metadata):
    if not re.fullmatch(r'monitor-growth-v[23](?:-[A-Za-z0-9_-]+)?',version):raise CoreError('GROWTH_VERSION_NOT_ACCEPTED','validation')
    directory=Path(root)/'monitor';directory.mkdir(parents=True,exist_ok=True)
    path=directory/'growth-version.json';temp=directory/('growth-version.'+uuid4().hex+'.tmp')
    temp.write_text(json.dumps({'version':version,**metadata},default=str,ensure_ascii=False,sort_keys=True))
    temp.replace(path)
