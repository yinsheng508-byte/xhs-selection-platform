"""Explicit operator history commands, independent of collection workers."""
import json
import os
from pathlib import Path

import typer
from sqlalchemy import create_engine

from xhs_platform.workbench.history_package import export_package, inspect_package

app = typer.Typer(help='手动传输资料和全部历史，不采集、不自动加入监控。', pretty_exceptions_show_locals=False)


@app.command('export')
def export(output: Path, expected_database: str = typer.Option(...), source_name: str = typer.Option(...),
           url_env: str = 'XHS_HISTORY_SOURCE_URL', goods_file: Path | None = None,
           data_root: Path | None = None):
    ids = goods_file.read_text().splitlines() if goods_file else None
    engine = create_engine(os.environ[url_env])
    try:
        result = export_package(engine, output, expected_database=expected_database,
                                source_name=source_name, goods_ids=ids, data_root=data_root)
        print(json.dumps(result, ensure_ascii=False))
    finally: engine.dispose()


@app.command('inspect')
def inspect(path: Path):
    print(json.dumps(inspect_package(path), ensure_ascii=False))



@app.command('apply')
def apply(path: Path, data_root: Path=Path('data')):
    from sqlalchemy import text

    from xhs_platform.core.config import load_settings
    from xhs_platform.workbench.history_import import apply_package
    settings=load_settings();engine=create_engine(settings.database_url.get_secret_value())
    try:
        with engine.connect() as conn:
            if conn.scalar(text('SELECT current_database()'))!=settings.expected_database:
                raise ValueError('Target database identity mismatch')
        print(json.dumps(apply_package(engine,path,data_root=data_root),ensure_ascii=False))
    finally:engine.dispose()



@app.command('rebuild')
def rebuild(run_id: str=typer.Option(...), data_root: Path=Path('data'), switch: bool=False):
    from sqlalchemy import text

    from xhs_platform.core.config import load_settings
    from xhs_platform.monitoring.growth_rebuild import rebuild as calculate
    settings=load_settings();engine=create_engine(settings.database_url.get_secret_value())
    try:
        with engine.connect() as conn:
            if conn.scalar(text('SELECT current_database()'))!=settings.expected_database:
                raise ValueError('Target database identity mismatch')
        print(json.dumps(calculate(engine,data_root,run_id,switch=switch),ensure_ascii=False,default=str))
    finally:engine.dispose()


@app.command('files-check')
def files_check(path: Path,data_root: Path=Path('data')):
    """补齐文件后追加校验回执，不覆盖原始事实或旧校验。"""
    from sqlalchemy import text
    from xhs_platform.core.config import load_settings
    from xhs_platform.workbench.history_import import _finish
    settings=load_settings();engine=create_engine(settings.database_url.get_secret_value())
    try:
        with engine.connect() as conn:
            if conn.scalar(text('SELECT current_database()'))!=settings.expected_database:raise ValueError('Target database identity mismatch')
        manifest=inspect_package(path)
        print(json.dumps(_finish(engine,manifest['batch_id'],manifest,data_root.resolve(),recheck_files=True),ensure_ascii=False))
    finally:engine.dispose()


if __name__ == '__main__': app()
