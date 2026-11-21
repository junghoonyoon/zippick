"""Read the same exe.dev source over verified HTTPS when SSH is unavailable.

Uses an existing SSH identity, a five-minute token limited to the same VM, and
read-only commands. Tokens remain in memory and never enter argv or logs.
"""
import base64
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import tarfile
import tempfile
import time

import process_runtime

ENDPOINT = 'https://exe.dev/exec'
MAX_RESPONSE = 64_000_000


class TransportError(OSError):
    """Public diagnostic only; never include response bodies or credentials."""


def _b64(value):
    return base64.urlsafe_b64encode(value).decode().rstrip('=')


def read_manifest(client, scan, source_root, saved_path):
    """Use a conditional response. A changed source returns its full list in the same call."""
    try:
        saved = json.loads(saved_path.read_bytes())
    except (OSError, ValueError):
        saved = None
    if not isinstance(saved, dict) or not saved:
        return json.loads(client.script(scan, source_root, limit=8_000_000))
    encoded = json.dumps(saved, sort_keys=True, separators=(',', ':')).encode()
    digest = hashlib.sha256(encoded).hexdigest()
    # Use the exact same remote scan and serialization as a full manifest request.
    conditional = ("import contextlib, hashlib, io, json, sys\n"
                   "buffer = io.StringIO()\n"
                   "with contextlib.redirect_stdout(buffer):\n"
                   + "\n".join("    " + line for line in scan.splitlines())
                   + "\nlisting = buffer.getvalue().strip()\n"
                   + "token = hashlib.sha256(listing.encode()).hexdigest()\n"
                   + "print(json.dumps(token) if token == sys.argv[2] else listing)")
    response = json.loads(client.script(conditional, source_root, digest, limit=8_000_000))
    return saved if response == digest else response


class Client:
    def __init__(self, host):
        match = re.fullmatch(r'([a-z0-9][a-z0-9-]{0,62})\.exe\.xyz', host)
        if not match:
            raise TransportError('https_source_host_unsupported')
        self.host, self.vm = host, match[1]
        self._token, self._expires = None, 0

    def _authenticate(self):
        if self._token and time.time() < self._expires - 30:
            return self._token
        try:
            config = process_runtime.run(['ssh', '-G', self.host], capture_output=True,
                                         text=True, check=True, timeout=5).stdout
            paths = [Path(line.split(None, 1)[1]).expanduser() for line in config.splitlines()
                     if line.startswith('identityfile ')]
            key = next((p for p in paths if p.is_file()), None)
            if key is None:
                raise TransportError('https_source_identity_missing')
            expires = int(time.time()) + 300
            payload = json.dumps({'exp': expires, 'cmds': ['ssh ' + self.vm]}, separators=(',', ':')).encode()
            signed = process_runtime.run(['ssh-keygen', '-Y', 'sign', '-f', str(key), '-n', 'v0@exe.dev'],
                                         input=payload, capture_output=True, check=True, timeout=8).stdout
            lines = signed.decode('ascii').strip().splitlines()
            if lines[0] != '-----BEGIN SSH SIGNATURE-----' or lines[-1] != '-----END SSH SIGNATURE-----':
                raise TransportError('https_source_signature_invalid')
            signature = base64.b64decode(''.join(lines[1:-1]), validate=True)
            self._token = 'exe0.' + _b64(payload) + '.' + _b64(signature)
            self._expires = expires
            return self._token
        except TransportError:
            raise
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            raise TransportError('https_source_authentication_failed') from None

    def execute(self, command, *, limit=MAX_RESPONSE):
        token = self._authenticate()
        # Configuration goes through stdin, not process arguments or a file.
        config = ('header = ' + json.dumps('Authorization: Bearer ' + token) + '\n'
                  'header = "Accept: application/x-ndjson"\n')
        body = shlex.join(['ssh', self.vm, command])
        try:
            response = process_runtime.run(
                ['curl', '--fail', '--silent', '--show-error', '--proto', '=https',
                 '--connect-timeout', '8', '--max-time', '35', '--max-filesize', str(limit * 2),
                 '--config', '-', '--data-binary', body, ENDPOINT],
                input=config.encode(), capture_output=True, check=True, timeout=40).stdout
        except subprocess.CalledProcessError as exc:
            code = {22: 'https_source_http_error', 28: 'https_source_timeout', 60: 'https_source_tls_failed'}.get(exc.returncode, 'https_source_transport_failed')
            raise TransportError(code) from None
        except (OSError, subprocess.SubprocessError):
            raise TransportError('https_source_transport_failed') from None
        output, exit_code = bytearray(), None
        try:
            for line in response.splitlines():
                row = json.loads(line)
                if exit_code is not None or not isinstance(row, dict) or len(row) != 1:
                    raise ValueError('invalid frame')
                if 'stdout' in row:
                    output.extend(base64.b64decode(row['stdout'], validate=True))
                elif 'stderr' in row:
                    # Diagnostics can include private filesystem paths. The
                    # remote exit code decides success; do not log their text.
                    base64.b64decode(row['stderr'], validate=True)
                elif 'exit_code' in row and type(row['exit_code']) is int:
                    exit_code = row['exit_code']
                else:
                    raise ValueError('invalid frame')
                if len(output) > limit:
                    raise ValueError('oversized output')
            if exit_code != 0:
                raise ValueError('missing or failed exit')
        except (ValueError, TypeError):
            raise TransportError('https_source_incomplete_or_failed_response') from None
        return bytes(output)

    def script(self, code, *arguments, limit=MAX_RESPONSE):
        return self.execute(shlex.join(['python3', '-c', code, *map(str, arguments)]), limit=limit)

    def copy(self, names, destination, previous, manifest):
        names = list(names)
        if any(name not in manifest or PurePosixPath(name).is_absolute() or '..' in PurePosixPath(name).parts for name in names):
            raise TransportError('https_source_path_invalid')
        old_manifest_path = previous / 'source-manifest.json' if previous else None
        old = json.loads(old_manifest_path.read_text()) if old_manifest_path and old_manifest_path.is_file() else {}
        changed = []
        for name in names:
            prior = previous / name if previous else None
            target = destination / name
            if (prior and prior.is_file() and not prior.is_symlink() and old.get(name) == manifest[name]
                    and prior.stat().st_size == manifest[name][0]):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.unlink(missing_ok=True)
                os.link(prior, target)
            else:
                changed.append(name)
        # Bounded batches keep the HTTPS command under its 30-second limit.
        batches, batch, size = [], [], 0
        for name in changed:
            if batch and (len(batch) >= 80 or size + manifest[name][0] > 220_000_000):
                batches.append(batch)
                batch, size = [], 0
            batch.append(name)
            size += manifest[name][0]
        if batch:
            batches.append(batch)
        for batch in batches:
            self._copy_batch(batch, destination, manifest)

    def _copy_batch(self, names, destination, manifest):
        root = getattr(self, 'source_root', None)
        if not root or not re.fullmatch(r'/[A-Za-z0-9_./-]+', root) or '..' in Path(root).parts:
            raise TransportError('https_source_root_invalid')
        code = '''import pathlib,sys,json,tarfile
root=pathlib.Path(sys.argv[1]).resolve(strict=True)
names=json.loads(sys.argv[2])
with tarfile.open(fileobj=sys.stdout.buffer,mode='w|gz',compresslevel=1) as archive:
 for name in names:
  path=root/name
  if path.is_symlink() or not path.is_file() or root not in path.resolve().parents:raise ValueError('invalid source path')
  archive.add(path,arcname=name,recursive=False)
'''
        raw = self.script(code, root, json.dumps(names, separators=(',', ':')))
        expected = set(names)
        seen = set()
        try:
            with tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz') as archive:
                for member in archive:
                    name = member.name
                    if (name not in expected or name in seen or not member.isfile()
                            or PurePosixPath(name).is_absolute() or '..' in PurePosixPath(name).parts
                            or member.size != manifest[name][0]):
                        raise TransportError('https_source_archive_invalid')
                    seen.add(name)
                    target = destination / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temp:
                        staged = Path(temp.name)
                        try:
                            source = archive.extractfile(member)
                            count = 0
                            while chunk := source.read(1_000_000):
                                count += len(chunk)
                                if count > member.size:
                                    raise TransportError('https_source_archive_invalid')
                                temp.write(chunk)
                            if count != member.size:
                                raise TransportError('https_source_archive_incomplete')
                        except BaseException:
                            staged.unlink(missing_ok=True)
                            raise
                    try:
                        os.replace(staged, target)
                    finally:
                        staged.unlink(missing_ok=True)
            if seen != expected:
                raise TransportError('https_source_archive_incomplete')
        except (tarfile.TarError, EOFError):
            raise TransportError('https_source_archive_invalid') from None
