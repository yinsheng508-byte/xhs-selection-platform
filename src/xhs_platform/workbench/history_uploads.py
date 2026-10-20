"""Validated private package storage; PG chunk receipts are the progress authority."""
import json
import re
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

from xhs_platform.contracts.core import CoreError
from xhs_platform.workbench.history_import import package_status
from xhs_platform.workbench.history_package import inspect_package


def package_path(root,batch):
    if not re.fullmatch(r'[a-f0-9]{64}',batch):raise CoreError('INVALID_HISTORY_BATCH','validation')
    path=Path(root)/'imports/history'/(batch+'.xhshistory')
    if not path.is_file():raise CoreError('HISTORY_PACKAGE_MISSING','validation')
    return path


def manifest_at(path):
    with ZipFile(path) as package:return json.loads(package.read('manifest.json'))


def register(root,content):
    directory=Path(root)/'imports/history';directory.mkdir(parents=True,exist_ok=True)
    temporary=directory/(uuid4().hex+'.tmp')
    try:
        temporary.write_bytes(content)
        try:manifest=inspect_package(temporary)
        except (ValueError,KeyError,OSError,__import__('zipfile').BadZipFile) as exc:
            raise CoreError('INVALID_HISTORY_PACKAGE','validation',message='历史数据包不完整或校验失败，请重新导出') from exc
        batch=manifest['batch_id']
        target=directory/(batch+'.xhshistory')
        if not target.exists():temporary.replace(target)
        return {'format':manifest['format'],'batch_id':batch,'complete':False,
                'expected':{k:v['count'] for k,v in manifest['tables'].items()}}
    finally:temporary.unlink(missing_ok=True)


def list_packages(engine,root):
    directory=Path(root)/'imports/history'
    paths=sorted(directory.glob('*.xhshistory'),key=lambda p:p.stat().st_mtime,reverse=True)[:50]
    items=[]
    for path in paths:
        manifest=manifest_at(path)
        items.append({**package_status(engine,manifest['batch_id'],manifest),
                      'source_name':manifest['source_name'],
                      'expected':{k:v['count'] for k,v in manifest['tables'].items()}})
    return {'items':items}
