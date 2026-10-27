"""Publish one fixed Web/API/Worker/scheduler release while collection is held.

No dependency installation, access recovery or DB rollback. Explicit tested
forward migration and edition bootstrap are available with --migrate.
The application backup preserves actual per-role images, not stale labels.
"""

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


def output(args):
    return subprocess.check_output(args, text=True)


def run(args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def inspect(name):
    return json.loads(output(["docker", "inspect", "xhs-workbench-" + name + "-1"]))[0]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def replace_text(path, value):
    temporary = path.with_name(path.name + ".release-next")
    temporary.write_text(value)
    temporary.chmod(0o600)
    temporary.replace(path)


def point(current, target):
    temporary = current.with_name("current.release-next")
    temporary.unlink(missing_ok=True)
    temporary.symlink_to(target)
    temporary.replace(current)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("/opt/xhs-workbench"))
    parser.add_argument("--web-root", type=Path,
                        default=Path("/var/www/workbench.example.com"))
    parser.add_argument("--migrate", action="store_true", help="Apply the tested forward migration and bootstrap a frozen edition after backup")
    parser.add_argument('--defer-edition',action='store_true',help='Keep the existing edition while the compatible release calculates its candidate')
    parser.add_argument('--rollback-image',help='Tested compatible image for the new schema head')
    parser.add_argument("--image", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--web-archive", required=True, type=Path)
    parser.add_argument("--web-sha256", required=True)
    parser.add_argument("--expected-api-image", required=True)
    parser.add_argument("--expected-worker-image", required=True)
    args = parser.parse_args()
    if args.migrate and not args.rollback_image:parser.error('--migrate requires the tested same-head --rollback-image')
    assert re.fullmatch(r"[0-9a-f]{40}", args.revision), "Full fixed commit required"
    os.umask(0o077)
    root = args.root.resolve()
    os.chdir(root)
    lock = (root / ".web-sales-release.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    roles = ("api", "worker", "scheduler")
    before = {role: inspect(role) for role in roles}
    assert before["api"]["Config"]["Image"] == args.expected_api_image
    assert all(before[r]["Config"]["Image"] == args.expected_worker_image
               for r in ("worker", "scheduler")), "Concurrent collector change"
    monitor = root / "data/monitor"
    assert json.loads((monitor / "access-state.hold.json").read_text())["held"], "Hold required"
    protected = {p: digest(p) for p in (monitor / "access-state.json",
                                      monitor / "access-state.hold.json",
                                      monitor / "growth-version.json")}
    assert digest(args.web_archive) == args.web_sha256
    image = json.loads(output(["docker", "image", "inspect", args.image]))[0]
    fallback_image=json.loads(output(['docker','image','inspect',args.rollback_image]))[0] if args.rollback_image else None
    assert image["Config"]["Labels"]["org.opencontainers.image.revision"] == args.revision
    assert "XHS_RELEASE_SHA=" + args.revision in image["Config"]["Env"]
    current = args.web_root / "current"
    old_web = current.resolve()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = root / "backups" / ("unified-" + args.revision[:10] + "-" + stamp)
    backup.mkdir(mode=0o700)
    (backup / "containers-private.json").write_text(json.dumps(before, indent=2))
    for name in ("compose.yaml", "release.env", "workbench.env", "db.env"):
        shutil.copy2(root / name, backup / name)
    if (root / "current-release.json").exists():
        shutil.copy2(root / "current-release.json", backup / "current-release.json")
    for path in protected:
        shutil.copy2(path, backup / path.name)
    with tarfile.open(backup / "static-before.tar.gz", "w:gz") as archive:
        archive.add(old_web, arcname="dist")
    source = backup / "source"
    source.mkdir()
    for role in ("api", "worker"):
        directory = source / role
        directory.mkdir()
        for name in ("src", "migrations", "alembic.ini", "pyproject.toml", "uv.lock"):
            run(["docker", "cp", f"xhs-workbench-{role}-1:/app/{name}", str(directory / name)],
                stdout=subprocess.DEVNULL)
    with tarfile.open(backup / "source-before.tar.gz", "w:gz") as archive:
        archive.add(source, arcname="source")
    shutil.rmtree(source)
    with (backup / "xhs_workbench.dump").open("wb") as stream:
        run(["docker", "exec", "xhs-workbench-db-1", "pg_dump", "-U", "postgres", "-Fc",
             "xhs_workbench"], stdout=stream)
    with (backup / "xhs_workbench.dump").open("rb") as stream, \
            (backup / "restore-list.txt").open("w") as listing:
        run(["docker", "exec", "-i", "xhs-workbench-db-1", "pg_restore", "--list"],
            stdin=stream, stdout=listing)
    old_images = {role: before[role]["Config"]["Image"] for role in roles}
    rollback_images={r:args.rollback_image for r in roles} if args.migrate else old_images
    manifest = {"created_at": datetime.now(timezone.utc).isoformat(), "old_images": old_images,
                'rollback_images':rollback_images,'rollback_image_id':fallback_image['Id'] if fallback_image else None,
                "old_web": str(old_web), "files": {
                    p.name: {"bytes": p.stat().st_size, "sha256": digest(p)}
                    for p in backup.iterdir() if p.is_file()}, "full_restore_performed": False}
    (backup / "manifest.json").write_text(json.dumps(manifest, indent=2))
    (backup / "ROLLBACK.md").write_text(
        "Keep collection held. Restore this backup's release.env, then recreate each role "
        "with its actual old_images value from manifest.json as the XHS_IMAGE environment "
        "override: docker compose --env-file release.env up -d --no-deps ROLE. "
        "After a schema migration use rollback_images (same head), restore the saved v2 growth pointer before starting old workers, and retain new facts. "
        "Atomically repoint the static current symlink to old_web from manifest.json. "
        "Restore the prior current-release.json if present. Preserve all new facts, "
        "hold/risk state and the database; do not load the old DB dump for application rollback.\n"
    )
    for name in ("compose.yaml", "release.env", "workbench.env", "db.env"):
        assert digest(root / name) == digest(backup / name), "Concurrent config change"
    assert all(inspect(r)["Id"] == before[r]["Id"] for r in roles)
    assert all(digest(p) == h for p, h in protected.items()), "Concurrent control change"
    new_web = current.parent / "releases" / ("unified-" + args.revision[:12])
    new_web.mkdir(exist_ok=True)
    with tarfile.open(args.web_archive) as archive:
        archive.extractall(new_web, filter="data")
    assert json.loads((new_web / "release.json").read_text())["release"] == args.revision
    for asset in (old_web / "assets").iterdir():
        if asset.is_file() and not (new_web / "assets" / asset.name).exists():
            shutil.copy2(asset, new_web / "assets" / asset.name)
    for directory, _, files in os.walk(new_web):
        Path(directory).chmod(0o755)
        for name in files:
            (Path(directory) / name).chmod(0o644)
    compose = ["docker", "compose", "--env-file", "release.env"]
    old_release = (root / "release.env").read_text()
    old_workbench = (root / "workbench.env").read_text()
    lines = [line for line in old_release.splitlines() if not line.startswith("XHS_IMAGE=")]
    lines.append("XHS_IMAGE=" + args.image)
    migrated=False
    try:
        replace_text(root / "release.env", "\n".join(lines) + "\n")
        publication = None
        if args.migrate:
            run(compose + ['run','--rm','--no-deps','api','.venv/bin/python','-m','alembic','upgrade','head'],
                env=os.environ | {'XHS_IMAGE':args.image})
            migrated=True
            if not args.defer_edition:
                publication = json.loads(output(compose + ['run','--rm','--no-deps','api','.venv/bin/python','-m',
                    'xhs_platform.display','--build','release:'+args.revision]))
                assert publication['status'] in ('published','unchanged'), publication
            feature_lines=[line for line in old_workbench.splitlines() if not line.startswith('XHS_DISPLAY_EDITIONS=')]
            feature_lines.append('XHS_DISPLAY_EDITIONS=true')
            replace_text(root/'workbench.env','\n'.join(feature_lines)+'\n')
        run(compose + ["up", "-d", "--no-deps", *roles],
            env=os.environ | {"XHS_IMAGE": args.image})
        for _ in range(75):
            time.sleep(1)
            actual = {r: inspect(r) for r in roles}
            if all(d["State"].get("Health", {}).get("Status") == "healthy"
                   for d in actual.values()):
                break
        else:
            raise RuntimeError("Unified services did not become healthy")
        for data in actual.values():
            assert data["Image"] == image["Id"]
            assert data["Config"]["Labels"]["org.opencontainers.image.revision"] == args.revision
            assert "XHS_RELEASE_SHA=" + args.revision in data["Config"]["Env"]
        health = json.load(urllib.request.urlopen("http://127.0.0.1:18320/health", timeout=5))
        assert health["status"] == "ok" and health["release"] == args.revision
        assert all(digest(p) == h for p, h in protected.items())
        point(current, new_web)
        result = {"deployed_at": datetime.now(timezone.utc).isoformat(), "revision": args.revision,
                  "image": args.image, "image_id": image["Id"], "web": str(new_web),
                  "backup": str(backup), "backup_dump": manifest["files"]["xhs_workbench.dump"],
                  "health": health, "collection_held": True, "schema_changed": bool(args.migrate), "publication": publication}
        replace_text(root / "current-release.json", json.dumps(result, indent=2))
    except Exception:
        rollback_release=old_release
        if migrated:
            rollback_release='\n'.join([line for line in old_release.splitlines() if not line.startswith('XHS_IMAGE=')]+['XHS_IMAGE='+args.rollback_image])+'\n'
        replace_text(root / "release.env", rollback_release)
        replace_text(root / "workbench.env", old_workbench)
        for role in roles:
            run(compose + ["up", "-d", "--no-deps", role],
                env=os.environ | {"XHS_IMAGE": rollback_images[role] if migrated else old_images[role]})
        if current.resolve() == new_web:
            point(current, old_web)
        raise
    # A disconnected SSH output stream must not roll back a committed release.
    print(json.dumps(result))


if __name__ == "__main__":
    main()
