"""Pull and verify the XHS joint backup outside the production server."""
import argparse,hashlib,json,os,subprocess
from pathlib import Path
from datetime import timezone,datetime
UTC=timezone.utc
HOST='root@workbench.example.com'
SSH=['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8',HOST]

def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    return h.hexdigest()


def pull(root):
    os.umask(0o077);root.mkdir(parents=True,exist_ok=True)
    value=json.loads(subprocess.check_output([*SSH,'python3 /opt/xhs-workbench/backup.py --latest'],text=True))
    path=value['path'];assert path and path.startswith('/opt/xhs-workbench/backups/joint/') and Path(path).name.replace('-','').isdigit()
    local=root/Path(path).name;local.mkdir(exist_ok=True)
    subprocess.run(['rsync','-a','--partial','-e','ssh -o BatchMode=yes -o ConnectTimeout=8',f'{HOST}:{path}/',str(local)+'/'],check=True)
    manifest=json.loads((local/'manifest.json').read_text())
    for name,receipt in manifest['archives'].items():
        assert Path(name).name==name and sha(local/name)==receipt['sha256'],f'Backup verification failed: {name}'
    manifest_sha=sha(local/'manifest.json');at=datetime.now(UTC).isoformat()
    (local/'offsite-verified.json').write_text(json.dumps({'at':at,'manifest_sha256':manifest_sha}))
    script="import json,pathlib; p=pathlib.Path("+repr(path)+");(p/'offsite-verified.json').write_text(json.dumps("+repr({'at':at,'manifest_sha256':manifest_sha})+"));s=pathlib.Path('/opt/xhs-workbench/data/monitor/backup-status.json');v=json.loads(s.read_text());v.update(offsite_verified=True,offsite_verified_at="+repr(at)+");s.write_text(json.dumps(v))"
    subprocess.run([*SSH,'python3 -'],input=script,text=True,check=True)
    return {'status':'verified','backup_id':local.name,'manifest_sha256':manifest_sha,'local_path':str(local)}


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--destination',type=Path,required=True);a=p.parse_args();print(json.dumps(pull(a.destination)))
