"""One authoritative source for collected apartment facts.

Production owns the collected files. Development reads an automatically refreshed,
read-only snapshot over the existing authenticated SSH connection. Calculated
scores, reports, personal settings and credentials are never transferred.
"""
import argparse
import datetime
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import base64

import config
import persistent_json_store
import process_runtime


SOURCE_HOST = os.environ.get("ZIPPICK_DATA_HOST", "maesuhalkkayo.exe.xyz")
SOURCE_ROOT = os.environ.get("ZIPPICK_DATA_ROOT", "/home/exedev/apps/zippick/shared/cache")
_REPLICA_NAME = os.environ.get("ZIPPICK_DATA_REPLICA", "").strip()
if _REPLICA_NAME and not re.fullmatch(r"[a-z0-9_-]{1,30}", _REPLICA_NAME):
    raise ValueError("공용 원본 복제본 이름이 올바르지 않아요.")
MIRROR_ROOT = config.CACHE_DIR / ("shared_source-" + _REPLICA_NAME if _REPLICA_NAME else "shared_source")
REFRESH_SECONDS = max(30, int(os.environ.get("ZIPPICK_DATA_REFRESH_SECONDS", "60")))
FACT_FILES = (
    "apartment_station_distances.json", "education_environment_records.json",
    "regional_price_index.json", "market_indicators.json", "regional_price_index_history.json",
    "building_register_records.json", "reconstruction_planning_records.json", "seoul_reconstruction_plans.json",
    "reconstruction_ordinance_verification.json", "price_data_revision.json", "building_register_crosschecks.json", "municipal_reconstruction_plans.json",
    "regional_reconstruction_plans.json", "redevelopment_planning.json", "renewal_notices.json", "resident_proposals.json",
)
REQUIRED_FILES = FACT_FILES[:2]
_LOCK = threading.RLock()
_SYNC_LOCK = threading.Lock()
_STOP = threading.Event()
_THREAD = None
_TRANSPORT = threading.local()
_LISTENERS = []
CONTROL_ROOT = Path("/tmp")


class SharedDataError(RuntimeError):
    pass


@functools.lru_cache(maxsize=16)
def _auto_mode(cache_dir, source_root):
    # 실행 경로는 프로세스 설정이다. 거래 한 건을 읽을 때마다 상위 경로의
    # 심볼릭 링크를 다시 풀지 않는다. 설정 경로가 바뀌면 별도 키를 쓴다.
    return "primary" if cache_dir.resolve() == Path(source_root) else "replica"


def mode():
    selected = os.environ.get("ZIPPICK_DATA_MODE", "auto").strip().lower()
    if selected not in {"auto", "primary", "replica", "isolated"}:
        raise SharedDataError("공용 데이터 실행 모드가 올바르지 않아요.")
    if selected != "auto":
        return selected
    # exe.dev releases all point to the same persistent source directory.
    return _auto_mode(config.CACHE_DIR, SOURCE_ROOT)


def read_only():
    return mode() == "replica"


def cache_path(relative):
    if read_only():
        return MIRROR_ROOT / "current" / relative
    return config.CACHE_DIR / relative


def require_writer():
    if read_only():
        raise SharedDataError("수집 자료는 운영 원본에서만 갱신해요. 로컬은 공용 원본을 읽어요.")


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _read_state():
    return persistent_json_store.read_json_object(MIRROR_ROOT / "status.json")


def revision():
    if not read_only():
        return ""
    try:
        current = MIRROR_ROOT / "current"
        # 동기화는 검증된 세대 디렉터리를 가리키는 링크를 한 번에 교체한다.
        # 링크 대상은 매번 읽어 다른 프로세스의 갱신도 즉시 감지하되,
        # 반복적인 전체 경로 resolve는 생략한다.
        target = os.readlink(current)
        version = os.path.basename(target)
        if re.fullmatch(r"[0-9a-f]{64}", version):
            return version if os.path.isdir(os.path.join(MIRROR_ROOT, target)) else ""
        return current.resolve(strict=True).name
    except OSError:
        # 이전 설치의 일반 디렉터리와 끊어진 링크도 기존과 같이 처리한다.
        try:
            return (MIRROR_ROOT / "current").resolve(strict=True).name
        except OSError:
            return ""


def data_revision():
    """A cheap, process-independent version for calculated transaction caches."""
    if read_only():
        return revision()
    path = cache_path("price_data_revision.json")
    try:
        stat = path.stat()
        version = f"{stat.st_mtime_ns}:{stat.st_size}"
    except OSError:
        version = "initial"
    for name, label in (("renewal_notices.json", "notices"), ("resident_proposals.json", "proposals")):
        try:
            info = cache_path(name).stat()
            version += f":{label}:{info.st_mtime_ns}:{info.st_size}"
        except FileNotFoundError:
            pass
    return version


@functools.lru_cache(maxsize=4)
def _market_revision(root, generation):
    # These two per-parcel files are not inputs to prices, sales or rankings.
    # Everything else (including coverage, stations and schools) invalidates them.
    try:
        manifest = json.loads((root / "generations" / generation / "source-manifest.json").read_text())
        if _manifest_revision(manifest) != generation:
            return generation
        for name in ("building_register_records.json", "reconstruction_planning_records.json"):
            manifest.pop(name, None)
        return _manifest_revision(manifest)
    except (OSError, ValueError, TypeError):
        return generation


def market_revision():
    revision = data_revision()
    if read_only() and re.fullmatch(r"[0-9a-f]{64}", revision or ""):
        return _market_revision(MIRROR_ROOT, revision)
    return revision


def bump_data_revision():
    """Publish a new version after any successful primary transaction write."""
    require_writer()
    path = cache_path("price_data_revision.json")
    with persistent_json_store.exclusive_file_lock(path):
        persistent_json_store.write_json_atomically(path, {
            "changedAt": _now(), "revision": str(time.time_ns()),
        })


def status():
    selected = mode()
    if selected != "replica":
        return {"mode": selected, "status": "primary" if selected == "primary" else "isolated"}
    state = _read_state()
    usable = all(cache_path(name).is_file() for name in REQUIRED_FILES)
    try:
        checked = datetime.datetime.fromisoformat(state.get("lastCheckedAt", ""))
        overdue = (datetime.datetime.now(datetime.timezone.utc) - checked).total_seconds() > REFRESH_SECONDS * 2 + 30
    except (ValueError, TypeError):
        overdue = True
    if usable and overdue and not state.get("error"):
        state["error"] = "공용 원본 연결 확인이 늦어지고 있어요. 마지막 정상 자료를 사용해요."
    return {**state, "mode": selected, "readOnly": True, "source": "운영 공용 원본",
            "revision": revision(), "status": ("stale" if state.get("error") else "ready") if usable else "unavailable"}


def subscribe(callback):
    with _LOCK:
        if callback not in _LISTENERS:
            _LISTENERS.append(callback)


_MANIFEST_SCRIPT = r'''
import json, pathlib, re, sys
root = pathlib.Path(sys.argv[1]).resolve(strict=True)
names = ["apartment_station_distances.json", "education_environment_records.json", "regional_price_index.json", "market_indicators.json", "regional_price_index_history.json", "building_register_records.json", "reconstruction_planning_records.json", "seoul_reconstruction_plans.json", "reconstruction_ordinance_verification.json", "price_data_revision.json", "building_register_crosschecks.json", "municipal_reconstruction_plans.json", "regional_reconstruction_plans.json", "redevelopment_planning.json", "renewal_notices.json", "resident_proposals.json"]
paths = [root / name for name in names]
paths += list((root / "molit_transactions").glob("*.json"))
files = {}
for path in paths:
    if not path.is_file() or path.is_symlink():
        continue
    relative = path.relative_to(root).as_posix()
    if relative not in names and not re.fullmatch(r"molit_transactions/(?:rent_|presale_)?\d{5}_\d{6}\.json", relative):
        continue
    stat = path.stat()
    files[relative] = [stat.st_size, stat.st_mtime_ns]
print(json.dumps(files, sort_keys=True, separators=(",", ":")))
'''

# Read the two frequently updated reconstruction sources and the complete
# manifest in one SSH request. The remote operation is read-only. Require each
# captured file to stay unchanged through its manifest check; the caller also
# compares every other file against the fully downloaded manifest.
_CAPTURE_SCRIPT = (
    "import base64, json, pathlib, sys\n"
    + "def scan():\n"
    + "\n".join("    " + line for line in _MANIFEST_SCRIPT.strip().splitlines()[:-1])
    + "\n    return files\n"
    + "root = pathlib.Path(sys.argv[1]).resolve(strict=True)\n"
    + "selected = ['building_register_records.json', 'reconstruction_planning_records.json', 'building_register_crosschecks.json', 'municipal_reconstruction_plans.json', 'regional_reconstruction_plans.json', 'reconstruction_ordinance_verification.json']\n"
    + "selected = [name for name in selected if not (root / name).is_file() or (root / name).stat().st_size <= 50000000]\n"
    + "for attempt in range(5):\n"
    + "    before = {}\n"
    + "    for name in selected:\n"
    + "        path = root / name\n"
    + "        if path.is_symlink(): raise ValueError('invalid source')\n"
    + "        if path.is_file():\n"
    + "            stat = path.stat()\n"
    + "            before[name] = [stat.st_size, stat.st_mtime_ns]\n"
    + "    content = {}\n"
    + "    for name in selected:\n"
    + "        if name in before:\n"
    + "            path = root / name\n"
    + "            if path.is_symlink() or before[name][0] > 50000000: raise ValueError('invalid source')\n"
    + "            content[name] = base64.b64encode(path.read_bytes()).decode('ascii')\n"
    + "    after = scan()\n"
    + "    if all(before.get(name) == after.get(name) for name in selected): break\n"
    + "else: raise ValueError('source changed')\n"
    + "print(json.dumps({'manifest': after, 'content': content}, separators=(',', ':')))\n"
)


def _ssh_options(*, fresh=False):
    # Reuse one authenticated connection; every refresh must not open a new login.
    # UNIX socket paths are kept short even when the project path is long.
    digest = hashlib.sha256((str(MIRROR_ROOT) + SOURCE_HOST).encode()).hexdigest()[:10]
    directory = CONTROL_ROOT / f"zippick-data-{os.getuid()}-{digest}"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or directory.stat().st_uid != os.getuid():
        raise SharedDataError("공용 데이터 연결 보관 위치를 확인해 주세요.")
    directory.chmod(0o700)
    return ["-oBatchMode=yes", "-oConnectTimeout=8",
            "-oControlMaster=no" if fresh else "-oControlMaster=auto",
            "-oControlPersist=120", "-oControlPath=none" if fresh else "-oControlPath=" + str(directory / "s"),
            "-oServerAliveInterval=15", "-oServerAliveCountMax=2"]


def _https_client():
    import shared_source_https
    client = getattr(_TRANSPORT, 'client', None)
    if client is None:
        client = shared_source_https.Client(SOURCE_HOST)
        client.source_root = SOURCE_ROOT
        _TRANSPORT.client = client
    return client


def _download_sources(command, names, incoming, previous, manifest):
    client = getattr(_TRANSPORT, 'client', None)
    if client is not None:
        client.copy(names, incoming, previous, manifest)
        return
    process_runtime.run(command, input="\n".join(names) + "\n", text=True,
                        check=True, capture_output=True, timeout=180)


def _https_manifest():
    import shared_source_https
    manifest = shared_source_https.read_manifest(_https_client(), _MANIFEST_SCRIPT, SOURCE_ROOT,
                                                MIRROR_ROOT / "current" / "source-manifest.json")
    return _validate_manifest(manifest)

def _retryable_connection_error(exc):
    if isinstance(exc, subprocess.TimeoutExpired):
        return True
    if isinstance(exc, subprocess.CalledProcessError):
        diagnostic = exc.stderr or ""
        if isinstance(diagnostic, bytes):
            diagnostic = diagnostic.decode("utf-8", errors="replace")
        diagnostic = diagnostic.lower()
        if any(word in diagnostic for word in ("permission denied", "host key verification failed", "host identification has changed")):
            return False
        return exc.returncode in (10, 12, 30, 35, 255) and any(word in diagnostic for word in (
            "timed out", "connection closed", "connection reset", "broken pipe", "mux_client", "connection refused"))
    return isinstance(exc, OSError) and not isinstance(exc, (FileNotFoundError, PermissionError))


def _source_manifest():
    if not re.fullmatch(r"[A-Za-z0-9_.@-]+", SOURCE_HOST) or SOURCE_HOST.startswith("-"):
        raise SharedDataError("공용 원본 서버 설정을 확인해 주세요.")
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", SOURCE_ROOT) or ".." in Path(SOURCE_ROOT).parts:
        raise SharedDataError("공용 원본 경로 설정을 확인해 주세요.")
    if getattr(_TRANSPORT, 'client', None) is not None:
        return _https_manifest()
    command = "python3 -c " + shlex.quote(_MANIFEST_SCRIPT) + " " + shlex.quote(SOURCE_ROOT)
    for attempt in range(2):
        try:
            result = process_runtime.run(
                ["ssh", *_ssh_options(fresh=bool(attempt)), SOURCE_HOST, command],
                check=True, capture_output=True, timeout=25, text=True,
            )
            break
        except (OSError, subprocess.SubprocessError) as exc:
            if not _retryable_connection_error(exc):
                raise
            if attempt:
                return _https_manifest()
    return _validate_manifest(json.loads(result.stdout))


def _validate_manifest(manifest):
    if not isinstance(manifest, dict) or not all(name in manifest for name in REQUIRED_FILES):
        raise SharedDataError("운영 원본의 역·학교 자료를 찾지 못했어요.")
    if not any(name.startswith("molit_transactions/") for name in manifest):
        raise SharedDataError("운영 원본의 실거래 자료를 찾지 못했어요.")
    for name, values in manifest.items():
        if name not in FACT_FILES and not re.fullmatch(r"molit_transactions/(?:rent_|presale_)?\d{5}_\d{6}\.json", name):
            raise SharedDataError("공용 원본에 허용되지 않은 파일이 있어요.")
        if not isinstance(values, list) or len(values) != 2 or not all(isinstance(value, int) and value >= 0 for value in values):
            raise SharedDataError("공용 원본의 파일 정보를 확인하지 못했어요.")
    return manifest


def _capture_reconstruction_sources():
    command = "python3 -c " + shlex.quote(_CAPTURE_SCRIPT) + " " + shlex.quote(SOURCE_ROOT)
    client = getattr(_TRANSPORT, 'client', None)
    if client is not None:
        value = json.loads(client.script(_CAPTURE_SCRIPT, SOURCE_ROOT))
    else:
        result = process_runtime.run(["ssh", *_ssh_options(), SOURCE_HOST, command],
                                     check=True, capture_output=True, timeout=40, text=True)
        value = json.loads(result.stdout)
    if not isinstance(value, dict):
        raise SharedDataError('공용 원본 응답 형식이 올바르지 않아요.')
    manifest = _validate_manifest(value.get('manifest'))
    content = value.get('content')
    expected = {'building_register_records.json', 'reconstruction_planning_records.json', 'building_register_crosschecks.json', 'municipal_reconstruction_plans.json', 'regional_reconstruction_plans.json', 'reconstruction_ordinance_verification.json'} & set(manifest)
    expected = {name for name in expected if manifest[name][0] <= 50000000}
    if not isinstance(content, dict) or set(content) != expected:
        raise SharedDataError('공용 원본의 재건축 자료를 온전히 받지 못했어요.')
    decoded = {}
    for name, encoded in content.items():
        data = base64.b64decode(encoded, validate=True)
        if len(data) != manifest[name][0]:
            raise SharedDataError('공용 원본의 재건축 자료 크기가 달라요.')
        decoded[name] = data
    return manifest, decoded


def _manifest_revision(manifest):
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _validate_snapshot(directory, manifest, previous=None):
    # Reuse only unchanged hard links to the last fully validated snapshot.
    # All newly copied files still need full validation before publication.
    previous_manifest = persistent_json_store.read_json_object(previous / "source-manifest.json") if previous else {}
    if previous and (previous / 'renewal_notices.json').exists() and 'renewal_notices.json' not in manifest:
        raise SharedDataError("공용 원본에서 기존 정비 고시 자료가 빠졌어요.")
    if previous and (previous / 'resident_proposals.json').exists() and 'resident_proposals.json' not in manifest:
        raise SharedDataError("공용 원본에서 주민 추진안 자료가 빠졌어요.")
    for name, (size, _mtime) in manifest.items():
        path = directory / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
            raise SharedDataError("공용 원본을 온전히 내려받지 못했어요.")
        prior = previous / name if previous else None
        try:
            unchanged = (prior is not None and previous_manifest.get(name) == manifest[name]
                         and not prior.is_symlink() and os.path.samefile(path, prior))
        except OSError:
            unchanged = False
        if unchanged:
            continue
        with path.open(encoding="utf-8") as source:
            value = json.load(source)
        if not isinstance(value, dict):
            raise SharedDataError("공용 자료 형식이 올바르지 않아요.")
        if name in REQUIRED_FILES and (not isinstance(value.get("records"), dict) or not value["records"]):
            raise SharedDataError("공용 원본의 역·학교 기록 형식이 올바르지 않아요.")
        if name.startswith("molit_transactions/") and not isinstance(value.get("items"), list):
            raise SharedDataError("공용 원본의 실거래 기록 형식이 올바르지 않아요.")
        if name == "reconstruction_planning_records.json":
            records = value.get("records")
            if not isinstance(records, dict) or any(not isinstance(entry, dict) for entry in records.values()):
                raise SharedDataError("공용 원본의 재건축 기준 기록 형식이 올바르지 않아요.")
        if name == "reconstruction_ordinance_verification.json":
            records = value.get("records")
            if not isinstance(records, dict) or any(not isinstance(entry, dict) for entry in records.values()):
                raise SharedDataError("공용 원본의 조례 확인 기록 형식이 올바르지 않아요.")
        if name == "seoul_reconstruction_plans.json":
            records = value.get("records")
            if (not isinstance(records, dict) or any(not isinstance(entry, dict) for entry in records.values())
                    or (records and (len(records) != value.get("totalCount")
                        or value.get("sourceUrl") != "https://data.seoul.go.kr/dataList/OA-23112/S/1/datasetView.do"
                        or any(not row.get("bsns_name") or not row.get("site_code_nm") or not row.get("basic_info_seq")
                               for row in records.values())))):
                raise SharedDataError("공용 원본의 서울 정비계획 전체 건수를 확인하지 못했어요.")
        if name == "resident_proposals.json":
            import resident_proposals
            try:
                resident_proposals.validate_snapshot(value)
                if (not value["records"] and previous and
                        persistent_json_store.read_json_object(previous / name).get("records")):
                    raise SharedDataError("기존 주민 추진안 자료가 모두 빠졌어요.")
            except (ValueError, KeyError, TypeError, AttributeError):
                raise SharedDataError("주민 추진안 자료 형식을 확인하지 못했어요.") from None
        if name == "renewal_notices.json":
            import renewal_notices
            try:
                renewal_notices.validate(value)
            except (ValueError, KeyError, TypeError, AttributeError):
                raise SharedDataError("공용 원본의 정비 고시 자료 형식을 확인하지 못했어요.") from None
        if name == "redevelopment_planning.json":
            from redevelopment_planning import validate_snapshot
            try:
                validate_snapshot(value)
                if value.get("synthetic"):
                    raise ValueError("isolated fixtures cannot be shared")
            except ValueError:
                raise SharedDataError("공용 원본의 도시계획 자료 형식을 확인하지 못했어요.") from None
        if name == "regional_reconstruction_plans.json":
            import regional_reconstruction_plans
            try:
                regional_reconstruction_plans.validate(value)
            except (ValueError, TypeError):
                raise SharedDataError("공용 원본의 지역 정비계획 전체 건수를 확인하지 못했어요.") from None
        if name in ("building_register_records.json", "building_register_crosschecks.json"):
            records = value.get("records")
            if not isinstance(records, dict) or any(not isinstance(entry, dict) for entry in records.values()):
                raise SharedDataError("공용 원본의 건축물대장 기록 형식이 올바르지 않아요.")
            for entry in records.values():
                snapshot = entry.get("snapshot")
                if snapshot is None:
                    continue
                if (not isinstance(snapshot, dict) or not isinstance(snapshot.get("records"), list)
                        or any(not isinstance(row, dict) for row in snapshot["records"])
                        or len(snapshot["records"]) != snapshot.get("totalCount")):
                    raise SharedDataError("공용 원본의 건축물대장 전체 건수를 확인하지 못했어요.")


def _connection_error_reason(exc):
    """Keep public reason codes separate from private command diagnostics."""
    import shared_source_https
    if isinstance(exc, shared_source_https.TransportError):
        return str(exc)
    if isinstance(exc, subprocess.TimeoutExpired):
        return "connection_timeout"
    if isinstance(exc, subprocess.CalledProcessError):
        diagnostic = exc.stderr or ""
        if isinstance(diagnostic, bytes):
            diagnostic = diagnostic.decode("utf-8", errors="replace")
        diagnostic = diagnostic.lower()
        if "timed out" in diagnostic:
            return "ssh_timeout"
        if "permission denied" in diagnostic:
            return "ssh_auth_failed"
        if "host key verification failed" in diagnostic or "host identification has changed" in diagnostic:
            return "ssh_host_key_failed"
        return "source_transfer_failed"
    if isinstance(exc, (ValueError, SharedDataError)):
        return "source_validation_failed"
    return "connection_failed"


def sync_once():
    if not read_only():
        return status()
    with _SYNC_LOCK, persistent_json_store.exclusive_file_lock(MIRROR_ROOT / "sync"):
        old = _read_state()
        incoming = None
        stage = "source_manifest"
        _TRANSPORT.client = None
        try:
            if old.get('transport') == 'https':
                _https_client()
            manifest = _source_manifest()
            version = _manifest_revision(manifest)
            changed = revision() != version
            if changed:
                generations = MIRROR_ROOT / "generations"
                generations.mkdir(parents=True, exist_ok=True)
                incoming = Path(tempfile.mkdtemp(prefix=".incoming-", dir=generations))
                previous = MIRROR_ROOT / "current"
                if _REPLICA_NAME and not previous.exists():
                    # Reuse the main replica's validated files on the first
                    # sync; the named replica still verifies against primary.
                    previous = config.CACHE_DIR / "shared_source" / "current"
                stage = "download"
                for attempt in range(2):
                    transport = shlex.join(["ssh", *_ssh_options(fresh=bool(attempt))])
                    command = ["rsync", "-a", "--checksum", "--files-from=-", "-e", transport]
                    if previous.exists():
                        command.append("--link-dest=" + str(previous.resolve()))
                    command += [SOURCE_HOST + ":" + SOURCE_ROOT.rstrip("/") + "/", str(incoming) + "/"]
                    try:
                        _download_sources(command, sorted(manifest), incoming,
                                          previous if previous.exists() else None, manifest)
                        break
                    except (OSError, subprocess.SubprocessError) as exc:
                        if attempt or not _retryable_connection_error(exc):
                            raise
                stage = "verify_source"
                # Collection can update a few files throughout a long initial
                # transfer. Catch up only those files, then still require a
                # completely unchanged source manifest before publishing.
                for attempt in range(4):
                    current_manifest = _source_manifest()
                    if current_manifest == manifest:
                        break
                    if attempt == 3:
                        captured_manifest, captured = _capture_reconstruction_sources()
                        remaining = {name for name in set(manifest) | set(captured_manifest)
                                     if manifest.get(name) != captured_manifest.get(name)} - set(captured)
                        if remaining:
                            raise SharedDataError("동기화 중 운영 자료가 갱신됐어요. 다음 주기에 다시 받아요.")
                        for name, data in captured.items():
                            path = incoming / name
                            path.parent.mkdir(parents=True, exist_ok=True)
                            # rsync may have hard-linked the prior generation;
                            # replace the directory entry, never write that inode.
                            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
                                temporary = Path(temp.name)
                                try:
                                    temp.write(data)
                                except BaseException:
                                    temporary.unlink(missing_ok=True)
                                    raise
                            try:
                                os.replace(temporary, path)
                            finally:
                                temporary.unlink(missing_ok=True)
                        manifest = captured_manifest
                        break
                    changed_names = {name for name in set(manifest) | set(current_manifest)
                                     if manifest.get(name) != current_manifest.get(name)}
                    for name in changed_names - set(current_manifest):
                        (incoming / name).unlink(missing_ok=True)
                    to_copy = sorted(changed_names & set(current_manifest))
                    if to_copy:
                        _download_sources(command, to_copy, incoming, previous if previous.exists() else None, current_manifest)
                    manifest = current_manifest
                version = _manifest_revision(manifest)
                stage = "validate_snapshot"
                _validate_snapshot(incoming, manifest, previous if previous.exists() else None)
                persistent_json_store.write_json_atomically(incoming / "source-manifest.json", manifest)
                destination = generations / version
                if not destination.exists():
                    incoming.rename(destination)
                    incoming = None
                next_link = MIRROR_ROOT / (".current-" + str(os.getpid()))
                next_link.unlink(missing_ok=True)
                next_link.symlink_to(destination)
                os.replace(next_link, MIRROR_ROOT / "current")
            state = {"lastCheckedAt": _now(), "lastSuccessAt": _now(), "error": "",
                     "transport": "https" if getattr(_TRANSPORT, 'client', None) is not None else "ssh",
                     "fileCount": len(manifest), "rawTransactionFiles": sum(name.startswith("molit_transactions/") for name in manifest)}
            persistent_json_store.write_json_atomically(MIRROR_ROOT / "status.json", state)
            if changed:
                for callback in tuple(_LISTENERS):
                    callback()
                # These directories contain only reproducible, downloaded facts.
                snapshots = sorted((MIRROR_ROOT / "generations").glob("[0-9a-f]" * 64), key=lambda path: path.stat().st_mtime, reverse=True)
                for obsolete in snapshots[3:]:
                    if obsolete != (MIRROR_ROOT / "current").resolve():
                        shutil.rmtree(obsolete)
        except (OSError, ValueError, SharedDataError, subprocess.SubprocessError) as exc:
            if isinstance(exc, subprocess.CalledProcessError):
                diagnostic = exc.stderr or ""
                if isinstance(diagnostic, bytes):
                    diagnostic = diagnostic.decode("utf-8", errors="replace")
                (MIRROR_ROOT / "connection-error.txt").write_text(diagnostic[-4000:], encoding="utf-8")
            persistent_json_store.write_json_atomically(MIRROR_ROOT / "status.json", {
                **old, "lastCheckedAt": _now(),
                "error": str(exc) if isinstance(exc, SharedDataError) else "공용 원본 연결 또는 자료 검증에 실패했어요. 마지막 정상 자료를 유지해요.",
                "errorStage": stage, "errorType": type(exc).__name__,
                "errorCode": getattr(exc, "returncode", None),
                "errorReason": _connection_error_reason(exc),
            })
        finally:
            _TRANSPORT.client = None
            if incoming and incoming.exists():
                shutil.rmtree(incoming)
        return status()


def start():
    global _THREAD
    if not read_only():
        return status()
    result = sync_once()
    if result["status"] == "unavailable":
        raise SharedDataError("공용 원본에 연결하지 못해 서버를 시작하지 않았어요. 연결 상태를 확인해 주세요.")
    with _LOCK:
        if _THREAD is None or not _THREAD.is_alive():
            _STOP.clear()

            def refresh():
                while not _STOP.wait(REFRESH_SECONDS):
                    sync_once()

            _THREAD = threading.Thread(target=refresh, name="shared-data-reader", daemon=True)
            _THREAD.start()
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="운영 공용 원본과 로컬 읽기 자료를 동기화한다.")
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()
    result = status() if args.status else sync_once()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(1 if result["status"] == "unavailable" or result.get("error") else 0)
