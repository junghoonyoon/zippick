import datetime as dt
import json
import os
import zipfile
from pathlib import Path

import import_building_register_bulk as bulk
import apartment_reconstruction as reconstruction
import pytest


def test_bulk_import_preserves_newer_source_and_rejects_damaged_archive(tmp_path, monkeypatch):
    fixture = json.loads((Path(__file__).parent / 'fixtures/haengdang_hanjin_reconstruction_20261115.json').read_text())
    entity = {**fixture['entity'], 'households': fixture['entry']['snapshot']['records'][0]['hhldCnt']}
    row = fixture['entry']['snapshot']['records'][0]
    values = [''] * 64
    for index, name in bulk.FIELDS.items():
        values[index] = str(row.get(name, ''))
    archive = tmp_path / 'data.zip'
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('mart_djy_02.txt', '|'.join(values) + '\n')
    download = dt.datetime(2026, 11, 10, tzinfo=dt.timezone.utc)
    os.utime(archive, (download.timestamp(), download.timestamp()))
    destination = tmp_path / 'records.json'
    monkeypatch.setattr(bulk.shared_data, 'require_writer', lambda: None)
    monkeypatch.setattr(bulk.shared_data, 'cache_path', lambda _: destination)
    result = bulk.import_archive(archive, [entity], '2026-09-30')
    assert result['inserted'] == 1
    stored = json.loads(destination.read_text())['records'][reconstruction.parcel_key(entity)]
    assert reconstruction.profile(entity, stored)['floorAreaRatio'] == 294.6
    assert stored['snapshot']['fetchedAt'] == download.isoformat()
    assert stored['snapshot']['referenceMonth'] == '2026-09'
    assert stored['snapshot']['referenceDatePrecision'] == 'day'
    newer = {'version': 1, 'records': {reconstruction.parcel_key(entity): fixture['entry']}}
    destination.write_text(json.dumps(newer))
    assert bulk.import_archive(archive, [entity], '2026-09-30')['preserved'] == 1
    assert json.loads(destination.read_text()) == newer | {'updatedAt': json.loads(destination.read_text())['updatedAt']}
    empty = {'version': 1, 'records': {reconstruction.parcel_key(entity): {'status': 'no_records', 'checkedAt': '2026-11-15'}}}
    destination.write_text(json.dumps(empty))
    assert bulk.import_archive(archive, [entity], '2026-09-30')['preserved'] == 1
    assert json.loads(destination.read_text())['records'] == empty['records']
    destination.unlink()
    second = {**entity, 'apartmentId': 'different-id'}
    ambiguous = bulk.import_archive(archive, [entity, second], '2026-09-30')
    assert ambiguous['ambiguousParcels'] == 1
    assert ambiguous['inserted'] == 0
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('mart_djy_02.txt', 'broken')
    before = destination.read_bytes()
    with pytest.raises(ValueError):
        bulk.import_archive(archive, [entity], '2026-09-30')
    assert destination.read_bytes() == before
