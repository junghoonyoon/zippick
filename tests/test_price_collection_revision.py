"""Old in-flight calculations and other processes cannot publish stale results."""
import json
import threading
from unittest import mock
from urllib.request import urlopen

import search_server
import momentum_signals


def test_old_budget_result_is_not_saved_under_a_new_source_version(tmp_path, monkeypatch):
    revision = ['first']
    monkeypatch.setattr(search_server.shared_data, 'data_revision', lambda: revision[0])
    monkeypatch.setattr(search_server, 'BUDGET_CACHE_DIR', tmp_path)
    key = search_server._budget_cache_key({'region': '예시구'})
    revision[0] = 'second'
    assert search_server._write_budget_cache(key, {'candidates': [{'name': '이전 결과'}]}) == 0
    assert not (tmp_path / f'{key}.json').exists()
    # Even an evicted key must not be stamped with the current version.
    search_server.BUDGET_KEY_SOURCE_REVISIONS.pop(key)
    assert search_server._write_budget_cache(key, {'candidates': [{'name': '이전 결과'}]}) == 0


def test_other_process_source_version_is_observed_on_next_request(monkeypatch):
    revision = ['first']
    monkeypatch.setattr(search_server.shared_data, 'data_revision', lambda: revision[0])
    monkeypatch.setattr(search_server, '_LAST_SOURCE_REVISION', None)
    search_server._observe_source_revision()
    momentum_signals._DISTRICT_MOMENTUM_CACHE[('example', 'first')] = {'count': 3}
    revision[0] = 'second'
    search_server._observe_source_revision()
    assert momentum_signals._DISTRICT_MOMENTUM_CACHE == {}
    assert search_server._LAST_SOURCE_REVISION == 'second'


def test_map_config_responds_while_transaction_revision_lock_is_held(monkeypatch):
    monkeypatch.setenv("ZIPPICK_DATA_MODE", "isolated")
    monkeypatch.setattr(search_server.config, "KAKAO_MAP_JAVASCRIPT_KEY", "test-map-key")
    monkeypatch.setattr(search_server.kakao_station_distances, "configured", lambda: True)
    with search_server.SearchServer(("127.0.0.1", 0), search_server.Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with search_server._SOURCE_REVISION_LOCK:
                with urlopen(f"http://127.0.0.1:{server.server_port}/api/map-config", timeout=2) as response:
                    assert response.status == 200
                    assert json.load(response) == {
                        "provider": "kakao", "configured": True,
                        "appKey": "test-map-key", "fallbackConfigured": True,
                    }
        finally:
            server.shutdown()
            worker.join()


def test_inflight_momentum_results_are_keyed_to_their_source_version(monkeypatch):
    revision = ['first']
    monkeypatch.setattr(momentum_signals.shared_data, 'data_revision', lambda: revision[0])
    monkeypatch.setattr(momentum_signals, '_district_region_key', lambda region: region)
    calls = []
    def pairs(_region, _province):
        calls.append(revision[0])
        return [(None, {'status': 'ok', 'momentumPct': 1 if revision[0] == 'first' else 7})] * 3
    monkeypatch.setattr(momentum_signals, '_district_entity_signals', pairs)
    momentum_signals._DISTRICT_MOMENTUM_CACHE.clear()
    assert momentum_signals._district_benchmark('예시구')['momentumPct'] == 1
    revision[0] = 'second'
    assert momentum_signals._district_benchmark('예시구')['momentumPct'] == 7
    assert calls == ['first', 'second']


def test_snapshot_revalidates_changed_files_but_reuses_verified_unchanged_hardlinks(tmp_path, monkeypatch):
    import os
    import shared_data
    previous, incoming = tmp_path / 'previous', tmp_path / 'incoming'
    previous.mkdir(); incoming.mkdir()
    name = 'molit_transactions/99999_202610.json'
    (previous / 'molit_transactions').mkdir(); (incoming / 'molit_transactions').mkdir()
    payload = json.dumps({'items': []})
    (previous / name).write_text(payload)
    os.link(previous / name, incoming / name)
    manifest = {name: [len(payload.encode()), 1]}
    (previous / 'source-manifest.json').write_text(json.dumps(manifest))
    original_load = json.load
    observed = []
    def load(stream, *args, **kwargs):
        observed.append(str(stream.name))
        return original_load(stream, *args, **kwargs)
    monkeypatch.setattr(shared_data.json, 'load', load)
    shared_data._validate_snapshot(incoming, manifest, previous)
    assert str(incoming / name) not in observed
    # Replacing the file, even with the same metadata, forces validation.
    (incoming / name).unlink(); (incoming / name).write_text('{bad json'.ljust(len(payload)))
    import pytest
    with pytest.raises(ValueError):
        shared_data._validate_snapshot(incoming, manifest, previous)


def test_replica_api_reports_source_version_with_connection_status(monkeypatch):
    import io
    monkeypatch.setattr(search_server.shared_data, "read_only", lambda: True)
    monkeypatch.setattr(search_server.shared_data, "status", lambda: {"status": "ready"})
    monkeypatch.setattr(search_server.shared_data, "data_revision", lambda: "version-1")
    handler = object.__new__(search_server.Handler)
    handler.send_response = lambda *_: None
    handler.send_header = lambda *_: None
    handler.end_headers = lambda: None
    handler.wfile = io.BytesIO()
    handler._json({"ok": True})
    assert json.loads(handler.wfile.getvalue())["sharedData"] == {"status": "ready", "dataRevision": "version-1"}
