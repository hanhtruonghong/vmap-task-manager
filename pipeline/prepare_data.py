"""Chuẩn bị dữ liệu tĩnh (chạy 1 lần, kết quả commit lên repo):
  1) data/aoi_h3_res8.txt.gz  : danh sách h3_index trích từ data/vietnam_h3_res8.geojson
  2) data/vn_provinces.geojson: ranh giới tỉnh/thành VN (admin_level=4) từ Overpass, đã đơn giản hóa

  python -m pipeline.prepare_data            # cả hai
  python -m pipeline.prepare_data --aoi      # chỉ AOI
  python -m pipeline.prepare_data --provinces
"""
from __future__ import annotations

import argparse
import gzip
import json
import re

import requests
from shapely.geometry import LineString, mapping
from shapely.ops import polygonize, unary_union

from .common import ROOT, load_config

OVERPASS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]


def build_aoi(cfg: dict):
    src = ROOT / "data" / "vietnam_h3_res8.geojson"
    pat = re.compile(rb'"h3_index"\s*:\s*"([0-9a-f]{15})"')
    cells = set()
    with open(src, "rb") as f:
        buf = b""
        while chunk := f.read(8 << 20):
            buf += chunk
            last = buf.rfind(b"\n")
            if last == -1:
                continue
            cells.update(m.group(1).decode() for m in pat.finditer(buf[:last]))
            buf = buf[last:]
        cells.update(m.group(1).decode() for m in pat.finditer(buf))
    out = ROOT / cfg["aoi_file"]
    with gzip.open(out, "wt", encoding="ascii", compresslevel=9) as f:
        f.write("\n".join(sorted(cells)))
    print(f"AOI: {len(cells)} ô H3 -> {out}")


def build_provinces(cfg: dict):
    query = """
    [out:json][timeout:600];
    area["ISO3166-1"="VN"]["admin_level"="2"]->.vn;
    relation(area.vn)["boundary"="administrative"]["admin_level"="4"];
    out geom;
    """
    data = None
    for url in OVERPASS:
        try:
            r = requests.post(url, data={"data": query}, timeout=900, headers={"User-Agent": cfg["user_agent"]})
            r.raise_for_status()
            data = r.json()
            print(f"Đã tải từ {url}")
            break
        except Exception as exc:  # thử máy chủ Overpass khác
            print(f"{url} lỗi: {exc}")
    if data is None:
        raise SystemExit("Không tải được ranh giới tỉnh từ Overpass")
    features = []
    for rel in data["elements"]:
        lines = []
        for m in rel.get("members", []):
            if m.get("type") == "way" and m.get("role") in ("outer", "inner", "") and m.get("geometry"):
                coords = [(p["lon"], p["lat"]) for p in m["geometry"]]
                if len(coords) >= 2:
                    lines.append(LineString(coords))
        polys = list(polygonize(unary_union(lines)))
        if not polys:
            continue
        geom = unary_union(polys).simplify(0.0005, preserve_topology=True)
        tags = rel.get("tags", {})
        features.append({
            "type": "Feature",
            "properties": {"name": tags.get("name", ""), "name_en": tags.get("name:en", ""), "osm_id": rel["id"]},
            "geometry": mapping(geom),
        })
    out = ROOT / cfg["provinces_file"]
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"type": "FeatureCollection", "features": features}, f, ensure_ascii=False)
    print(f"Tỉnh/thành: {len(features)} -> {out}")
    for ft in sorted(features, key=lambda x: x["properties"]["name"]):
        print("  ", ft["properties"]["name"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--aoi", action="store_true")
    ap.add_argument("--provinces", action="store_true")
    a = ap.parse_args()
    cfg = load_config()
    both = not a.aoi and not a.provinces
    if a.aoi or both:
        build_aoi(cfg)
    if a.provinces or both:
        build_provinces(cfg)


if __name__ == "__main__":
    main()
