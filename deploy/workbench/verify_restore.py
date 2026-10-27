"""Verify a joint backup against a restored isolated database, with no platform HTTP."""
import argparse,hashlib,json,tarfile,time
from pathlib import Path
from sqlalchemy import create_engine,text
from sqlalchemy.engine import make_url


def verify(backup,url):
    database_name=make_url(url).database
    if database_name not in ('xhs_system_refactor_restore','xhs_system_refactor_rehearsal'):raise ValueError('Explicit isolated restore DB required')
    start=time.monotonic();backup=Path(backup);destination=backup/'restore-files';destination.mkdir(exist_ok=True)
    manifest=json.loads((backup/'manifest.json').read_text())
    for archive_name in manifest.get('data_archives',['data.tar.gz']):
        if Path(archive_name).name!=archive_name:raise ValueError('Unsafe archive name')
        with tarfile.open(backup/archive_name) as archive:
            for m in archive.getmembers():
                if not (destination/m.name).resolve().is_relative_to(destination.resolve()) or m.issym() or m.islnk():raise ValueError('Unsafe archive member')
            archive.extractall(destination,filter='data')
    files=[]
    for name in manifest.get('file_manifests',['file-manifest.json']):
        if Path(name).name!=name:raise ValueError('Unsafe manifest name')
        files+=json.loads((backup/name).read_text())['files']
    mismatch=[];declared={r['path']:r for r in files}
    for r in files:
        p=destination/r['path']
        if not p.resolve().is_relative_to(destination.resolve()):raise ValueError('Unsafe file manifest path')
        if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest()!=r['sha256']:mismatch.append(r['path'])
    engine=create_engine(url);missing=[];reference_mismatch=[];expired=0
    def referenced(relative,expected,type_,size=None):
        target=destination/relative
        if not target.resolve().is_relative_to(destination.resolve()):
            missing.append({'type':type_,'path':relative,'reason':'outside_restore_root'});return
        if relative not in declared or not target.is_file():
            missing.append({'type':type_,'path':relative,'reason':'not_in_backup_or_missing'});return
        if not expected or declared[relative]['sha256']!=expected or (size is not None and target.stat().st_size!=size):
            reference_mismatch.append({'type':type_,'path':relative})
    with engine.connect() as c,c.begin():
        c.execute(text('SET TRANSACTION READ ONLY'))
        if c.scalar(text('select current_database()'))!=database_name:raise ValueError('Wrong restore DB')
        for r in c.execute(text("select relative_path,kind,delete_after,sha256,size_bytes from evidence_files")).mappings():
            if not (destination/r['relative_path']).is_file():
                if r['kind']=='monitor_http_daily' and r['delete_after']<__import__('datetime').datetime.now(__import__('datetime').timezone.utc):expired+=1
                else:referenced(r['relative_path'],r['sha256'],'evidence',r['size_bytes'])
            else:referenced(r['relative_path'],r['sha256'],'evidence',r['size_bytes'])
        for r in c.execute(text("select local_path,sha256 from goods_images where download_status='saved'")).mappings():
            if r['local_path']:referenced(r['local_path'],r['sha256'],'cover')
            else:missing.append({'type':'cover','path':None,'reason':'saved_without_path'})
        counts={table:c.scalar(text('select count(*) from '+table)) for table in ('goods','shops','goods_monitor_observations','shop_monitor_observations','workbench_watchlists','workbench_submissions')}
        version=c.scalar(text('select version_num from alembic_version'))
    result={'database':database_name,'schema':version,'file_count':len(files),'manifest_mismatch':mismatch,'missing_required':missing,
        'reference_digest_mismatch':reference_mismatch,'expired_daily_bodies':expired,'counts':counts,'verification_seconds':time.monotonic()-start,'platform_http':0,
        'status':'passed' if not mismatch and not missing and not reference_mismatch else 'failed'}
    (backup/'restore-verification.json').write_text(json.dumps(result,indent=2));return result


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('backup',type=Path);p.add_argument('--env-file',type=Path,required=True);a=p.parse_args()
    from dotenv import dotenv_values
    print(json.dumps(verify(a.backup,dotenv_values(a.env_file)['XHS_DATABASE_URL'])))
