"""Read-only, lossless selected-history packages; no collection or task creation."""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile

from sqlalchemy import MetaData, Table, inspect, or_, select, text

FORMAT = 'xhs-history-v1'
ORDER = ('shops', 'goods', 'keywords', 'product_categories', 'goods_categories',
         'evidence_files', 'source_hits', 'collection_observations',
         'goods_monitor_observations', 'shop_monitor_observations', 'goods_images')


def encoded(value):
    return json.dumps(value, default=str, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def checksum(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def safe_path(value):
    path = PurePosixPath(value)
    if not value or path.is_absolute() or '..' in path.parts or '\\' in value:
        raise ValueError('Unsafe history package path')
    return str(path)


def export_package(engine, destination, *, expected_database, source_name, goods_ids=None,
                   shop_ids=None, data_root=None):
    """A single read-only snapshot; only explicitly selected local objects are exported."""
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    manifest = {'format': FORMAT, 'source_name': source_name, 'database': expected_database,
                'exported_at': datetime.now(UTC).isoformat(), 'tables': {}, 'files': []}
    with engine.connect().execution_options(isolation_level='REPEATABLE READ') as conn, conn.begin():
        conn.execute(text('SET TRANSACTION READ ONLY'))
        if conn.scalar(text('SELECT current_database()')) != expected_database:
            raise ValueError('Source database identity mismatch')
        names = set(inspect(conn).get_table_names())
        meta = MetaData()
        tables = {n: Table(n, meta, autoload_with=conn) for n in ORDER if n in names}
        g, s = tables['goods'], tables['shops']
        selected_g = set(conn.scalars(select(g.c.goods_id).where(
            g.c.goods_id.in_(goods_ids) if goods_ids is not None else text('true'))))
        selected_s = set(conn.scalars(select(g.c.seller_id).where(g.c.goods_id.in_(selected_g)))) - {None}
        selected_s.update(conn.scalars(select(s.c.seller_id).where(
            s.c.seller_id.in_(shop_ids or []) if goods_ids is not None or shop_ids is not None else text('true'))))
        def entities(t):
            return or_((t.c.entity_type == 'goods') & t.c.entity_platform_id.in_(selected_g),
                       (t.c.entity_type == 'shop') & t.c.entity_platform_id.in_(selected_s))
        conditions = {'goods': g.c.goods_id.in_(selected_g), 'shops': s.c.seller_id.in_(selected_s)}
        for name in ('source_hits', 'collection_observations'):
            if name in tables: conditions[name] = entities(tables[name])
        for name, key, ids in [('goods_categories','goods_id',selected_g),
                               ('goods_images','goods_id',selected_g),
                               ('goods_monitor_observations','goods_id',selected_g),
                               ('shop_monitor_observations','seller_id',selected_s)]:
            if name in tables: conditions[name] = tables[name].c[key].in_(ids)
        if 'keywords' in tables:
            hits = tables['source_hits']
            conditions['keywords'] = tables['keywords'].c.id.in_(select(hits.c.keyword_id).where(entities(hits)))
        if 'product_categories' in tables:
            gc = tables['goods_categories']
            conditions['product_categories'] = tables['product_categories'].c.id.in_(select(gc.c.category_id).where(gc.c.goods_id.in_(selected_g)))
        evidence_ids = set()
        for name in ('collection_observations','goods_monitor_observations','shop_monitor_observations'):
            if name in tables:
                evidence_ids.update(conn.scalars(select(tables[name].c.evidence_ref).where(conditions[name])))
        if 'evidence_files' in tables: conditions['evidence_files'] = tables['evidence_files'].c.id.in_(evidence_ids-{None})
        if goods_ids is None and shop_ids is None:
            for name in ('keywords', 'product_categories', 'evidence_files'):
                if name in tables: conditions[name] = text('true')
        file_refs = {}
        with ZipFile(destination, 'w', compression=ZIP_DEFLATED, compresslevel=6) as package:
            for name in ORDER:
                if name not in tables: continue
                table = tables[name]
                query = select(table).where(conditions.get(name, text('false'))).order_by(*table.primary_key.columns)
                digest = hashlib.sha256(); count = 0
                with package.open(f'tables/{name}.jsonl', 'w') as out:
                    for row in conn.execution_options(stream_results=True).execute(query).mappings():
                        value = dict(row); line = (encoded(value)+'\n').encode()
                        out.write(line); digest.update(line); count += 1
                        if name == 'evidence_files' and row['relative_path']:
                            file_refs[row['relative_path']] = row['sha256']
                        if name == 'goods_images' and row['local_path'] and row['sha256']:
                            file_refs[row['local_path']] = row['sha256']
                manifest['tables'][name] = {'count': count, 'sha256': digest.hexdigest()}
            conn.execution_options(stream_results=False)
            root = Path(data_root).resolve() if data_root else None
            for relative, sha in sorted(file_refs.items()):
                safe_path(relative)
                path = (root/relative).resolve() if root else None
                bundled = bool(path and path.is_relative_to(root) and path.is_file())
                if bundled:
                    if hashlib.sha256(path.read_bytes()).hexdigest() != sha:
                        raise ValueError('Source attachment checksum mismatch')
                    package.write(path, 'files/'+relative)
                manifest['files'].append({'path': relative, 'sha256': sha, 'bundled': bundled})
            manifest['batch_id'] = checksum({'source': source_name, 'tables': manifest['tables'], 'files': manifest['files']})
            package.writestr('manifest.json', encoded(manifest))
    return manifest


def inspect_package(path):
    """Validate contents before mutation; never execute or extract archive paths."""
    with ZipFile(path) as package:
        entries = package.infolist()
        if len(entries) != len(set(x.filename for x in entries)):
            raise ValueError('Duplicate archive entries')
        if sum(x.file_size for x in entries) > 2 * 1024**3:
            raise ValueError('History package exceeds expanded limit')
        for item in entries: safe_path(item.filename)
        manifest = json.loads(package.read('manifest.json'))
        if manifest.get('format') != FORMAT or not manifest.get('source_name'):
            raise ValueError('Unsupported history package')
        expected = checksum({'source': manifest['source_name'], 'tables': manifest['tables'], 'files': manifest['files']})
        if manifest.get('batch_id') != expected: raise ValueError('Manifest identity mismatch')
        for name, info in manifest['tables'].items():
            if name not in ORDER: raise ValueError('Unsupported history table')
            count = 0; digest = hashlib.sha256()
            with package.open(f'tables/{name}.jsonl') as source:
                for line in source:
                    json.loads(line); digest.update(line); count += 1
            if count != info['count'] or digest.hexdigest() != info['sha256']:
                raise ValueError('History table checksum mismatch')
        for item in manifest['files']:
            safe_path(item['path'])
            if item['bundled']:
                digest = hashlib.sha256()
                with package.open('files/'+item['path']) as source:
                    for chunk in iter(lambda: source.read(1024*1024), b''): digest.update(chunk)
                if digest.hexdigest() != item['sha256']: raise ValueError('Attachment checksum mismatch')
    return manifest
