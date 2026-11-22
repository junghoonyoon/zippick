"""Prepare a small transport patch; retain the existing snapshot publisher."""
import difflib
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path('/Users/jay/Documents/집픽')
OUT = ROOT / 'outputs/https-source-repair-20261120/review'
OUT.mkdir(parents=True, exist_ok=True)
relative = 'pipeline/shared_data.py'
old = (SOURCE / relative).read_text()
new = old


def replace(before, after):
    global new
    assert new.count(before) == 1, before[:80]
    new = new.replace(before, after, 1)


replace('_THREAD = None\n_LISTENERS = []', '_THREAD = None\n_TRANSPORT = threading.local()\n_LISTENERS = []')
replace('def _source_manifest():\n', '''def _https_client():
    import shared_source_https
    client = getattr(_TRANSPORT, 'client', None)
    if client is None:
        client = shared_source_https.Client(SOURCE_HOST)
        client.source_root = SOURCE_ROOT
        _TRANSPORT.client = client
    return client


def _https_manifest():
    import shared_source_https
    manifest = shared_source_https.read_manifest(_https_client(), _MANIFEST_SCRIPT, SOURCE_ROOT,
                                                MIRROR_ROOT / "current" / "source-manifest.json")
    return _validate_manifest(manifest)


def _download_sources(command, names, incoming, previous, manifest):
    client = getattr(_TRANSPORT, 'client', None)
    if client is not None:
        client.copy(names, incoming, previous, manifest)
        return
    process_runtime.run(command, input="\\n".join(names) + "\\n", text=True,
                        check=True, capture_output=True, timeout=180)


def _source_manifest():
''')
replace('    command = "python3 -c " + shlex.quote(_MANIFEST_SCRIPT) + " " + shlex.quote(SOURCE_ROOT)\n', '''    if getattr(_TRANSPORT, 'client', None) is not None:
        return _https_manifest()
    command = "python3 -c " + shlex.quote(_MANIFEST_SCRIPT) + " " + shlex.quote(SOURCE_ROOT)
''')
replace('        except (OSError, subprocess.SubprocessError):\n            if attempt:\n                raise\n    return _validate_manifest(json.loads(result.stdout))', '''        except (OSError, subprocess.SubprocessError) as exc:
            if attempt:
                if _connection_error_reason(exc) not in ('ssh_timeout', 'connection_timeout', 'source_transfer_failed', 'connection_failed'):
                    raise
                return _https_manifest()
    return _validate_manifest(json.loads(result.stdout))''')
replace('    result = process_runtime.run(["ssh", *_ssh_options(), SOURCE_HOST, command],\n                                 check=True, capture_output=True, timeout=40, text=True)\n    value = json.loads(result.stdout)', '''    client = getattr(_TRANSPORT, 'client', None)
    if client is not None:
        value = json.loads(client.script(_CAPTURE_SCRIPT, SOURCE_ROOT))
    else:
        result = process_runtime.run(["ssh", *_ssh_options(), SOURCE_HOST, command],
                                     check=True, capture_output=True, timeout=40, text=True)
        value = json.loads(result.stdout)''')
replace('def _connection_error_reason(exc):\n    """Keep public reason codes separate from private command diagnostics."""\n', '''def _connection_error_reason(exc):
    """Keep public reason codes separate from private command diagnostics."""
    import shared_source_https
    if isinstance(exc, shared_source_https.TransportError):
        return str(exc)
''')
replace('        stage = "source_manifest"\n        try:\n            manifest = _source_manifest()', '''        stage = "source_manifest"
        _TRANSPORT.client = None
        try:
            if old.get('transport') == 'https':
                _https_client()
            manifest = _source_manifest()''')
replace('                process_runtime.run(command, input="\\n".join(sorted(manifest)) + "\\n", text=True,\n                               check=True, capture_output=True, timeout=180)', '                _download_sources(command, sorted(manifest), incoming, previous if previous.exists() else None, manifest)')
replace('                        process_runtime.run(command, input="\\n".join(to_copy) + "\\n", text=True,\n                                            check=True, capture_output=True, timeout=180)', '                        _download_sources(command, to_copy, incoming, previous if previous.exists() else None, current_manifest)')
replace('            state = {"lastCheckedAt": _now(), "lastSuccessAt": _now(), "error": "",', '''            state = {"lastCheckedAt": _now(), "lastSuccessAt": _now(), "error": "",
                     "transport": "https" if getattr(_TRANSPORT, 'client', None) is not None else "ssh",''')
replace('        finally:\n            if incoming and incoming.exists():', '        finally:\n            _TRANSPORT.client = None\n            if incoming and incoming.exists():')
target = OUT / relative
target.parent.mkdir(parents=True, exist_ok=True)
target.write_text(new)
manifest = []
for name in ['shared_source_https.py', 'shared_data.py']:
    path = 'pipeline/' + name
    if name != 'shared_data.py':
        (OUT / path).write_bytes((ROOT / path).read_bytes())
    original = SOURCE / path
    manifest.append({'path': path, 'beforeSha256': hashlib.sha256(original.read_bytes()).hexdigest() if original.exists() else None,
                     'afterSha256': hashlib.sha256((OUT / path).read_bytes()).hexdigest()})
path = 'tests/test_shared_source_https.py'
target = OUT / path
target.parent.mkdir(parents=True, exist_ok=True)
target.write_bytes((ROOT / path).read_bytes())
original = SOURCE / path
manifest.append({'path': path, 'beforeSha256': hashlib.sha256(original.read_bytes()).hexdigest() if original.exists() else None,
                 'afterSha256': hashlib.sha256(target.read_bytes()).hexdigest()})
(OUT / 'shared_data.py.patch').write_text('\n'.join(difflib.unified_diff(old.splitlines(), new.splitlines(), fromfile=relative, tofile=relative, lineterm=''))+'\n')
(OUT / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
print('Prepared HTTPS transport and existing publisher hook')
