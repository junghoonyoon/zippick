#!/usr/bin/env python3
"""Remove only recoverable, unchanged release snapshots under the deployment lock."""
import fcntl
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile

ROOT = Path(os.environ.get('ZIPPICK_APP_ROOT', '/home/exedev/apps/zippick'))
REPO = Path(os.environ.get('ZIPPICK_DEPLOY_REPO', '/home/exedev/zippick'))
KEEP = 5


def unchanged(path, commit):
    if not (path / 'pipeline/cache').is_symlink():
        return False
    if (path / 'pipeline/cache').resolve() != (ROOT / 'shared/cache').resolve():
        return False
    if not (path / '설정.txt').is_symlink():
        return False
    proc = subprocess.Popen(['git', '-C', str(REPO), 'archive', commit], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    allowed = {'pipeline/cache', '설정.txt'}
    good = True
    try:
        with tarfile.open(fileobj=proc.stdout, mode='r|') as archive:
            for member in archive:
                name = member.name.rstrip('/')
                if name == 'pipeline/cache' or name.startswith('pipeline/cache/'):
                    continue
                allowed.add(name)
                target = path / name
                if member.isdir():
                    good &= target.is_dir() and not target.is_symlink()
                elif member.isfile():
                    if target.is_symlink() or not target.is_file() or target.stat().st_size != member.size:
                        good = False
                        continue
                    src = archive.extractfile(member)
                    with target.open('rb') as dst:
                        while chunk := src.read(1024 * 1024):
                            if chunk != dst.read(len(chunk)):
                                good = False
                                break
                elif member.issym():
                    good &= target.is_symlink() and os.readlink(target) == member.linkname
                else:
                    good = False
        if proc.wait() != 0:
            good = False
    except (OSError, tarfile.TarError):
        proc.kill()
        proc.wait()
        return False
    if not good:
        return False
    for base, dirs, files in os.walk(path, followlinks=False):
        # Python bytecode is derived from the checked-in sources. A cache
        # containing any other file or symlink is preserved for inspection.
        for dirname in list(dirs):
            cachedir = Path(base) / dirname
            if dirname == '__pycache__' and not cachedir.is_symlink():
                if any(not child.is_file() or child.is_symlink() or child.suffix != '.pyc'
                       for child in cachedir.iterdir()):
                    return False
                dirs.remove(dirname)
        for name in dirs + files:
            relative = (Path(base) / name).relative_to(path).as_posix()
            if relative not in allowed:
                return False
    return True


def main():
    releases = ROOT / 'releases'
    with (ROOT / 'deploy.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = (ROOT / 'current').resolve(strict=True)
        candidates = sorted((p for p in releases.iterdir() if not p.is_symlink() and p.is_dir()
                             and re.fullmatch(r'[0-9a-f]{40}', p.name)),
                            key=lambda p: p.stat().st_mtime_ns, reverse=True)
        protected = set(candidates[:KEEP]) | {current}
        removed = 0
        for path in candidates:
            if path in protected:
                continue
            if not unchanged(path, path.name):
                print(f'보존: {path.name} (원본과 다르거나 확인 불가)', flush=True)
                continue
            if (ROOT / 'current').resolve(strict=True) == path:
                continue
            shutil.rmtree(path)
            removed += 1
            print(f'정리: {path.name}', flush=True)
        print(f'릴리스 {removed}개 정리, 최근 {KEEP}개와 현재 릴리스 보존', flush=True)

if __name__ == '__main__':
    try:
        main()
    except (OSError, subprocess.SubprocessError) as exc:
        print(f'릴리스 정리 실패: {exc}', file=sys.stderr)
        sys.exit(1)
