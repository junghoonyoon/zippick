"""Authenticated HTTPS fallback must publish only a complete validated source."""
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import time

import pytest
import shared_data as shared
import shared_source_https as https


def frames(data=b'hello', exit_code=0):
    return b'\n'.join(json.dumps(x).encode() for x in [
        {'stdout': base64.b64encode(data).decode()}, {'exit_code': exit_code}])


@pytest.fixture(autouse=True)
def clear_transport():
    shared._TRANSPORT.client = None
    yield
    shared._TRANSPORT.client = None


def client(monkeypatch, response):
    c = https.Client('maesuhalkkayo.exe.xyz')
    monkeypatch.setattr(c, '_authenticate', lambda: 'temporary-secret')
    monkeypatch.setattr(https.process_runtime, 'run', lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=response))
    return c


def test_same_vm_short_lived_auth_is_not_logged_or_put_in_argv(tmp_path, monkeypatch):
    key = tmp_path / 'existing-key'
    key.write_text('placeholder; test never reads key contents')
    calls = []
    signed_payload = []
    def run(command, **kwargs):
        calls.append((command, kwargs))
        if command[:2] == ['ssh', '-G']:
            return subprocess.CompletedProcess(command, 0, stdout='identityfile ' + str(key) + '\n')
        if command[0] == 'ssh-keygen':
            signed_payload.append(json.loads(kwargs['input']))
            return subprocess.CompletedProcess(command, 0, stdout=b'-----BEGIN SSH SIGNATURE-----\nc2ln\n-----END SSH SIGNATURE-----\n')
        assert command[0] == 'curl'
        assert '--insecure' not in command and '-k' not in command
        assert command[-1] == 'https://exe.dev/exec'
        assert command[command.index('--proto') + 1] == '=https'
        assert b'Authorization: Bearer exe0.' in kwargs['input']
        assert all('exe0.' not in str(x) for x in command)
        return subprocess.CompletedProcess(command, 0, stdout=frames())
    monkeypatch.setattr(https.process_runtime, 'run', run)
    c = https.Client('maesuhalkkayo.exe.xyz')
    assert c.script('print("hello")') == b'hello'
    assert signed_payload[0]['cmds'] == ['ssh maesuhalkkayo']
    assert 250 <= signed_payload[0]['exp'] - time.time() <= 300
    assert c.script('print("hello")') == b'hello'
    assert len(signed_payload) == 1


@pytest.mark.parametrize('response', [
    b'{"stdout":"aGk="}', b'{"stdout":"aGk="}\n{"exit_code":1}',
    b'{"error":"private command failed"}', b'{"stdout":"!!!"}\n{"exit_code":0}',
    b'{"exit_code":0}\n{"stdout":"aGk="}', b'not json',
])
def test_incomplete_failed_or_invalid_frames_cannot_become_source(response, monkeypatch):
    c = client(monkeypatch, response)
    with pytest.raises(https.TransportError) as error:
        c.execute('true')
    assert 'private' not in str(error.value)


def test_response_size_limit_and_tls_failure_fail_closed(monkeypatch):
    c = client(monkeypatch, frames(b'large'))
    with pytest.raises(https.TransportError): c.execute('true', limit=2)
    def denied(*a, **k):
        raise subprocess.CalledProcessError(60, ['curl'], stderr=b'secret diagnostic')
    monkeypatch.setattr(https.process_runtime, 'run', denied)
    with pytest.raises(https.TransportError, match='https_source_tls_failed'):
        c.execute('true')


def archive(entries):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as tar:
        for name, value, kind in entries:
            info = tarfile.TarInfo(name)
            info.size = len(value)
            if kind == 'symlink': info.type, info.linkname = tarfile.SYMTYPE, '/private'
            tar.addfile(info, io.BytesIO(value))
    return buffer.getvalue()


@pytest.mark.parametrize('entries', [
    [('../escape.json', b'{}', 'file')], [('safe.json', b'{}', 'symlink')],
    [('safe.json', b'{}', 'file'), ('safe.json', b'{}', 'file')],
    [('safe.json', b'long', 'file')], [],
])
def test_archive_cannot_escape_incoming_or_hide_missing_members(tmp_path, monkeypatch, entries):
    c = https.Client('maesuhalkkayo.exe.xyz')
    c.source_root = '/home/exedev/apps/zippick/shared/cache'
    monkeypatch.setattr(c, 'script', lambda *a, **k: archive(entries))
    incoming = tmp_path / 'incoming'
    incoming.mkdir()
    with pytest.raises(https.TransportError):
        c._copy_batch(['safe.json'], incoming, {'safe.json': [2, 123]})
    assert not (tmp_path / 'escape.json').exists()


def test_download_replaces_directory_entry_without_mutating_prior_generation(tmp_path, monkeypatch):
    previous, incoming = tmp_path / 'previous', tmp_path / 'incoming'
    previous.mkdir(); incoming.mkdir()
    (previous / 'safe.json').write_bytes(b'{}')
    os.link(previous / 'safe.json', incoming / 'safe.json')
    c = https.Client('maesuhalkkayo.exe.xyz'); c.source_root = '/home/exedev/apps/zippick/shared/cache'
    monkeypatch.setattr(c, 'script', lambda *a, **k: archive([('safe.json', b'{"new":1}', 'file')]))
    c._copy_batch(['safe.json'], incoming, {'safe.json': [9, 124]})
    assert (previous / 'safe.json').read_bytes() == b'{}'
    assert (incoming / 'safe.json').read_bytes() == b'{"new":1}'


@pytest.mark.parametrize('timeout_kind', ['ssh', 'process'])
def test_ssh_timeout_uses_https_and_auth_failure_does_not(monkeypatch, timeout_kind):
    manifest = {'apartment_station_distances.json':[2,1], 'education_environment_records.json':[2,1], 'molit_transactions/11440_202610.json':[12,1]}
    fake = type('Source', (), {'script': lambda *a, **k: json.dumps(manifest).encode()})()
    seen = []
    def timeout(command, **kwargs):
        seen.append(command)
        if timeout_kind == 'process':
            raise subprocess.TimeoutExpired(command, 25)
        raise subprocess.CalledProcessError(255, command, stderr='Connection timed out during banner exchange')
    monkeypatch.setattr(shared.process_runtime, 'run', timeout)
    monkeypatch.setattr(shared, '_https_client', lambda: fake)
    assert shared._source_manifest() == manifest
    assert len(seen) == 2
    def auth_failure(command, **kwargs):
        raise subprocess.CalledProcessError(255, command, stderr='Permission denied (publickey).')
    monkeypatch.setattr(shared.process_runtime, 'run', auth_failure)
    with pytest.raises(subprocess.CalledProcessError): shared._source_manifest()


def test_https_publishes_only_verified_complete_generation_and_keeps_good_one_on_failure(tmp_path, monkeypatch):
    monkeypatch.setenv('ZIPPICK_DATA_MODE', 'replica')
    monkeypatch.setattr(shared, 'MIRROR_ROOT', tmp_path / 'mirror')
    monkeypatch.setattr(shared, '_LISTENERS', [])
    values = {'apartment_station_distances.json': {'records': {'one': {'status': 'ok'}}},
              'education_environment_records.json': {'records': {'one': {'score': 80}}},
              'molit_transactions/11440_202610.json': {'items': []}}
    raw = {name: json.dumps(value).encode() for name, value in values.items()}
    manifest = {name: [len(value), 1] for name, value in raw.items()}
    class Source:
        broken = False
        def script(self, *args, **kwargs): return json.dumps(manifest).encode()
        def copy(self, names, incoming, previous, requested):
            for name in names:
                target = incoming / name; target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b'bad' if self.broken else raw[name])
    fake = Source()
    def get_client(): shared._TRANSPORT.client = fake; return fake
    monkeypatch.setattr(shared, '_https_client', get_client)
    def timed_out(*a, **k): raise subprocess.CalledProcessError(255, ['ssh'], stderr='Connection timed out during banner exchange')
    monkeypatch.setattr(shared.process_runtime, 'run', timed_out)
    good = shared.sync_once()
    assert good['status'] == 'ready' and good['transport'] == 'https'
    version = shared.revision()
    # Successful HTTPS remains the next sync's route; no repeated SSH timeout.
    assert shared.sync_once()['status'] == 'ready'
    manifest['education_environment_records.json'][1] = 2
    fake.broken = True
    failed = shared.sync_once()
    assert failed['status'] == 'stale' and shared.revision() == version
    assert json.loads(shared.cache_path('education_environment_records.json').read_text()) == values['education_environment_records.json']


def test_conditional_manifest_round_trip(tmp_path):
    import sys
    import hashlib
    path = tmp_path / 'saved.json'
    saved = {'station': [123, 456]}
    path.write_text(json.dumps(saved))
    class Source:
        listing = saved
        response = None
        def script(self, code, root, *args, limit):
            self.response = subprocess.check_output([sys.executable, '-c', code, root, *args])
            return self.response
    client = Source()
    def read():
        scan = 'import json\nprint(json.dumps(' + repr(client.listing) + ',sort_keys=True,separators=(",",":")))'
        return https.read_manifest(client, scan, '/', path)
    assert read() == saved
    assert json.loads(client.response) == hashlib.sha256(b'{"station":[123,456]}').hexdigest()
    client.listing = {'station': [124, 457]}
    assert read() == client.listing and json.loads(client.response) == client.listing
    path.write_text('{')
    assert read() == client.listing
