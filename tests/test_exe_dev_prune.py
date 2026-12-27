import importlib.util
import os
from pathlib import Path
import subprocess

MODULE = Path(__file__).resolve().parents[1] / 'deploy/exe-dev/prune-releases.py'
spec = importlib.util.spec_from_file_location('prune_releases', MODULE)
prune = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prune)


def test_prune_keeps_recent_current_modified_and_shared_data(tmp_path, monkeypatch):
    repo = tmp_path / 'repo'
    repo.mkdir()
    subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    subprocess.run(['git', '-C', str(repo), 'config', 'user.email', 'test@example.com'], check=True)
    subprocess.run(['git', '-C', str(repo), 'config', 'user.name', 'Test'], check=True)
    (repo / 'pipeline').mkdir()
    (repo / 'pipeline' / 'tracked').write_text('code')
    (repo / 'file').write_text('original')
    subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(repo), 'commit', '-qm', 'fixture'], check=True)
    sha = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()
    root = tmp_path / 'app'
    releases = root / 'releases'
    releases.mkdir(parents=True)
    shared = root / 'shared/cache'
    shared.mkdir(parents=True)
    (shared / 'source').write_text('important')
    for i in range(8):
        folder = releases / (format(i, '040x'))
        (folder / 'pipeline').mkdir(parents=True)
        (folder / 'pipeline/cache').symlink_to(shared)
        (folder / '설정.txt').symlink_to(tmp_path / 'settings')
        (folder / 'file').write_text('original')
        (folder / 'pipeline' / 'tracked').write_text('code')
        os.utime(folder, (i+1, i+1))
    # Test valid Git identity without relying on multiple real fixture commits.
    old = releases / format(0, '040x')
    renamed = releases / sha
    old.rename(renamed)
    os.utime(renamed, (1, 1))
    current = releases / format(7, '040x')
    (root / 'current').symlink_to(current)
    monkeypatch.setattr(prune, 'ROOT', root)
    monkeypatch.setattr(prune, 'REPO', repo)
    cache = renamed / 'pipeline' / '__pycache__'
    cache.mkdir()
    (cache / 'tracked.cpython-312.pyc').write_bytes(b'bytecode')
    assert prune.unchanged(renamed, sha)
    (renamed / 'extra').write_text('keep')
    assert not prune.unchanged(renamed, sha)
    (renamed / 'extra').unlink()
    os.utime(renamed, (1, 1))
    prune.main()
    assert not renamed.exists()
    assert current.exists()
    assert (shared / 'source').read_text() == 'important'
    assert all((releases / format(i, '040x')).exists() for i in range(3, 8))
