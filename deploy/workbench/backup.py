"""Daily XHS-only joint backup. No finance paths, shared services, or auto recovery."""
import argparse,fcntl,hashlib,io,json,os,shutil,subprocess,tarfile
from datetime import timezone,datetime
UTC=timezone.utc
from zoneinfo import ZoneInfo
from pathlib import Path

ROOT=Path('/opt/xhs-workbench')
CONFIG=('compose.yaml','release.env','workbench.env','db.env','current-release.json')

def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    return h.hexdigest()


def save(path,value):
    temp=path.with_suffix('.tmp');temp.write_text(json.dumps(value,default=str));temp.chmod(0o644 if path.name=='backup-status.json' else 0o600);temp.replace(path)


def backup(*,force=False):
    os.umask(0o077);os.chdir(ROOT)
    lock=(ROOT/'.joint-backup.lock').open('a');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    destination=ROOT/'backups/joint';destination.mkdir(exist_ok=True,parents=True)
    day=datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
    completed=[]
    for candidate in sorted(destination.iterdir()):
        if not (candidate/'manifest.json').is_file():continue
        entry=json.loads((candidate/'manifest.json').read_text())
        entry_day=entry.get('backup_day') or datetime.fromisoformat(entry['created_at']).astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat()
        if entry_day==day:completed.append(candidate)
    if completed and not force:return {'status':'existing','path':str(completed[-1])}
    stamp=datetime.now(UTC).strftime('%Y%m%d-%H%M%S');target=destination/(stamp+'.pending');target.mkdir(mode=0o700)
    status=ROOT/'data/monitor/backup-status.json'
    save(status,{'status':'running','started_at':datetime.now(UTC)})
    def dump(name,args):
        with (target/name).open('wb') as out:subprocess.run(['docker','exec','xhs-workbench-db-1',*args],stdout=out,check=True)
    try:
        dump('database.dump',['pg_dump','-U','postgres','-d','xhs_workbench','-Fc'])
        dump('schema.sql',['pg_dump','-U','postgres','-d','xhs_workbench','--schema-only','--no-owner','--no-privileges'])
        with (target/'database.dump').open('rb') as source:
            subprocess.run(['docker','exec','-i','xhs-workbench-db-1','pg_restore','--list'],stdin=source,stdout=subprocess.DEVNULL,check=True)
        with tarfile.open(target/'config.tar.gz','w:gz',compresslevel=1) as archive:
            for name in CONFIG:archive.add(ROOT/name,arcname=name,recursive=False)
        # Immutable covers, uploads and evidence are captured alongside risk/hold.
        # The manifest distinguishes intentionally expired daily bodies on restore.
        files=[]
        with tarfile.open(target/'data.tar.gz','w:gz',compresslevel=1) as archive:
            for path in sorted((ROOT/'data').rglob('*')):
                if path.is_symlink():raise RuntimeError('Unexpected symlink in backup scope')
                if not path.is_file():continue
                try:
                    content=path.read_bytes();info=archive.gettarinfo(str(path),arcname=str(path.relative_to(ROOT/'data')));info.size=len(content)
                    archive.addfile(info,io.BytesIO(content))
                    files.append({'path':str(path.relative_to(ROOT/'data')),'bytes':len(content),'sha256':hashlib.sha256(content).hexdigest()})
                except FileNotFoundError:
                    if not path.is_relative_to(ROOT/'data/evidence/monitoring-daily'):raise
        save(target/'file-manifest.json',{'files':files})
        manifest={'status':'complete','database':'xhs_workbench','backup_day':day,'created_at':datetime.now(UTC),'file_count':len(files),
            'archives':{p.name:{'sha256':sha(p),'bytes':p.stat().st_size} for p in target.iterdir() if p.is_file()},
            'network_recovery_allowed':False,'restore_policy':'isolated database, no Worker/scheduler; preserve risk and hold'}
        save(target/'manifest.json',manifest);final=destination/stamp;target.rename(final)
        save(status,{'status':'complete','created_at':manifest['created_at'],'backup_id':stamp,'file_count':len(files),
            'manifest_sha256':sha(final/'manifest.json'),'offsite_verified':False})
        # Never remove a sole good backup: deletion requires a verified outside copy.
        all_=sorted(p for p in destination.iterdir() if (p/'manifest.json').is_file())
        for old in all_[:-3]:
            if (old/'offsite-verified.json').is_file():shutil.rmtree(old)
        return {'status':'complete','path':str(final),'manifest_sha256':sha(final/'manifest.json')}
    except Exception as exc:
        save(status,{'status':'failed','at':datetime.now(UTC),'error_type':type(exc).__name__});raise


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--force',action='store_true');p.add_argument('--latest',action='store_true');a=p.parse_args()
    if a.latest:
        choices=sorted(p for p in (ROOT/'backups/joint').glob('*') if (p/'manifest.json').is_file())
        print(json.dumps({'path':str(choices[-1]) if choices else None}))
    else:print(json.dumps(backup(force=a.force)))
