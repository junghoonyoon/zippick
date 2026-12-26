"""Extract mapped rail platform polygons from an OpenStreetMap PBF for offline measurement."""
import argparse
from datetime import date
import json
from pathlib import Path


def extract(path):
    import osmium
    from shapely import from_wkb
    from shapely.geometry import mapping

    factory = osmium.geom.WKBFactory()
    features, station_by_member = {}, {}

    class Platforms(osmium.SimpleHandler):
        def relation(self, relation):
            tags = relation.tags
            if tags.get("public_transport") != "stop_area":
                return
            station = tags.get("name:ko") or tags.get("name")
            if station:
                for member in relation.members:
                    if member.role in ("", "platform") and member.type in ("w", "r"):
                        station_by_member[(member.type, member.ref)] = (station, relation.id)

        def area(self, area):
            tags = area.tags
            # Railway variants use this tag. Public transport platforms alone
            # can be bus stops and are deliberately excluded.
            explicitly_rail = any(tags.get(mode) == "yes" for mode in ("train", "subway", "light_rail", "tram", "monorail"))
            rail_platform = tags.get("railway") == "platform" or (
                tags.get("public_transport") == "platform" and explicitly_rail)
            if not rail_platform or tags.get("disused") == "yes" or tags.get("access") == "private":
                return
            try:
                geometry = from_wkb(bytes.fromhex(factory.create_multipolygon(area)))
            except (ValueError, RuntimeError):
                return
            if geometry.is_empty or not geometry.is_valid:
                return
            west, south, east, north = geometry.bounds
            if not (124 <= west < east <= 132 and 33 <= south < north <= 39):
                return
            identity = ("w" if area.from_way() else "r", area.orig_id())
            features[identity] = {
                "type": "Feature", "geometry": mapping(geometry),
                "properties": {"platformId": f"{identity[0]}{identity[1]}", "name": tags.get("name")},
            }

    with osmium.io.Reader(str(path)) as reader:
        timestamp = reader.header().get("osmosis_replication_timestamp")
    if not timestamp:
        raise ValueError("OpenStreetMap extract is missing its timestamp")
    Platforms().apply_file(str(path), locations=True)
    for key, feature in features.items():
        if key in station_by_member:
            name, relation = station_by_member[key]
            feature["properties"].update(stationName=name, stationId=f"r{relation}")
    return {"type": "FeatureCollection", "asOf": date.fromisoformat(timestamp[:10]).isoformat(),
            "sourceUrl": "https://www.openstreetmap.org/copyright", "features": list(features.values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pbf", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    output = extract(args.pbf)
    args.output.write_text(json.dumps(output, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"{output['asOf']} · platforms {len(output['features'])}")


if __name__ == "__main__":
    main()
