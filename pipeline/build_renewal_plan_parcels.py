"""Export exact registry parcels for members named in reviewed renewal plans."""
import argparse
import csv
import json
from pathlib import Path

from collect_bundang_zones import MASTER, OUTPUT as BUNDANG
from collect_regional_zones import OUTPUT as REGIONAL
from persistent_json_store import write_json_atomically
from redevelopment_planning_batch import CADASTRE_SOURCE, cadastral_parcels


def build(archives):
    from shapely.geometry import mapping, shape
    from shapely.ops import transform
    from pyproj import Transformer

    ids = {key for path in (BUNDANG, REGIONAL) for key in json.loads(path.read_text())['members']}
    with MASTER.open(encoding='utf-8-sig') as stream:
        parcels = {row['단지고유번호']: row['필지고유번호'] for row in csv.DictReader(stream)
                   if row['단지고유번호'] in ids}
    if set(parcels) != ids:
        raise ValueError('missing member registry identities')
    geometries = cadastral_parcels(archives, parcels.values())
    result = {}
    for key, pnu in sorted(parcels.items()):
        if pnu not in geometries:
            continue
        row = geometries[pnu]
        geometry = transform(Transformer.from_crs(row['crs'], 4326, always_xy=True).transform,
                             shape(row['geometry'])).simplify(0.000003, preserve_topology=True)
        west, south, east, north = geometry.bounds
        if not geometry.is_valid or not (124 < west < east < 132 and 33 < south < north < 39):
            raise ValueError(f'invalid parcel geometry {pnu}')
        point = geometry.representative_point()
        coordinates = mapping(geometry)['coordinates']
        def compact(values):
            return [round(v, 7) if isinstance(v, float) else compact(v) for v in values]
        result[key] = dict(pnu=pnu, asOf=row['asOf'], latitude=round(point.y,7), longitude=round(point.x,7),
                           geometry=dict(type=geometry.geom_type, coordinates=compact(coordinates)))
    if not result:
        raise ValueError('no parcel geometry found')
    return dict(sourceUrl=CADASTRE_SOURCE, members=result)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('archives', nargs='+', type=Path)
    args = parser.parse_args()
    result = build(args.archives)
    write_json_atomically(args.output, result, indent=None)
    print(len(result['members']), 'matched registry members')
