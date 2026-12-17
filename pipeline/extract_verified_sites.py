"""Extract the October 2026 HUB release into a private staging directory.

Usage: python pipeline/extract_verified_sites.py STAGING YYYY-MM-DD REB_CSV
STAGING holds zpNNNN.zip for each release ID and site_sources.json with hashes.
Never writes to the shared register caches. Keep only main register rows, not
individual ownership or unit records.
"""
import collections
import csv
import datetime as dt
import hashlib
import json
from pathlib import Path
import sys
import zipfile

import apartment_reconstruction as recon
import building_register_identity as ids
from evaluate_reconstruction_ai import catalogue
import real_estate_search as search


def save(root, name, data):
    (root / (name + '.json')).write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')


def extract(root, day, reb_path):
    sources = json.loads((root / 'site_sources.json').read_text())
    for code, (release, expected) in sources.items():
        path = reb_path if code == 'reb' else root / f'zp{code}.zip'
        if not release.startswith('20260831' if code == 'reb' else 'OPN20261120'):
            raise ValueError('Unexpected release ' + code)
        with path.open('rb') as f:
            if hashlib.file_digest(f, 'sha256').hexdigest() != expected:
                raise ValueError('Source mismatch ' + code)
    entities = {e['apartmentId']: dict(e, keys=[ids.parcel_key(p) for p in
                ids.variants(e, recon.parcel(e), day=day)]) for e in catalogue(search)[0]}
    save(root, 'entities', entities)
    wanted = {k.encode() for e in entities.values() for k in e['keys']}
    reb = collections.defaultdict(list)
    with reb_path.open(encoding='cp949') as f:
        for row in csv.DictReader(f):
            i = row['단지고유번호'].strip()
            if i in entities:
                reb[i].append({k: v.strip() for k, v in row.items()})
    save(root, 'reb', reb)
    # Scan both sides of the lot relation before filtering title and recap rows.
    linked, title_keys, register_ids = set(), set(), set()
    for code, offset in [('0305', 8), ('0302', 10), ('0303', 8), ('0301', 9),
                         ('0201', 3), ('0101', 3), ('0212', 2), ('0215', 3), ('0202', 4)]:
        rows = collections.defaultdict(list)
        scope = title_keys if code == '0301' else wanted
        if code in ('0302', '0303'):
            scope = wanted | linked
        with zipfile.ZipFile(root / f'zp{code}.zip') as archive:
            member, = archive.namelist()
            with archive.open(member) as stream:
                for count, raw in enumerate(stream, 1):
                    if code == '0301' and raw.split(b'|', 5)[4] not in (b'1', b'2', b'3'):
                        continue
                    a = raw.rstrip(b'\r\n').split(b'|')
                    key = b''.join(a[3:4] + a[5:9] if code == '0215' else a[offset:offset+5])
                    if code == '0305':
                        sub = b''.join(a[23:28])
                        if key in wanted or sub in wanted:
                            linked.update([key, sub])
                            rows[key.decode()].append([a[0].decode(), sub.decode(), a[3].decode()])
                    elif key in scope:
                        rows[key.decode()].append([x.decode() for x in a])
                        if code in ('0302', '0303'):
                            title_keys.add(key)
                        if code == '0303':
                            register_ids.add(a[0])
        if not rows:
            raise ValueError('Empty extract ' + code)
        save(root, 'base' if code == '0301' else code, rows)
        print(code, count, len(rows), flush=True)
    floors = collections.defaultdict(lambda: collections.defaultdict(float))
    with zipfile.ZipFile(root / 'zp0304.zip') as archive:
        with archive.open('mart_djy_04.txt') as stream:
            for raw in stream:
                pk = raw.partition(b'|')[0]
                if pk not in register_ids:
                    continue
                a = raw.rstrip().split(b'|')
                area = float(a[28] or 0)
                row = floors[pk.decode()]
                row['gross'] += area
                row['main'+a[29].decode()] += area
                row['level'+a[18].decode()] += area
                if a[29] == b'1':
                    row['sub'+a[18].decode()] += area
    save(root, 'floors', floors)


if __name__ == '__main__':
    extract(Path(sys.argv[1]), dt.date.fromisoformat(sys.argv[2]), Path(sys.argv[3]))
