"""Bước 1 – Query: lấy changeset OSM Public trong lãnh thổ VN, lọc golden tag + ô H3, đổ vào Task Manager.

Chạy:
  python -m pipeline.step1                         # tự động: từ mốc sync cuối đến mốc 00:00 gần nhất
  python -m pipeline.step1 --start 2026-11-01 --end 2026-11-03
  python -m pipeline.step1 --start ... --end ... --dry-run   # không ghi DB, xuất out/step1_*.csv/json
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta

import h3
from shapely.geometry import Point, shape
from shapely.strtree import STRtree

from .common import ROOT, VN_TZ, fmt_vn, latest_slot, load_aoi, load_config, parse_dt
from .osm_api import Element, OsmApi

log = logging.getLogger("step1")


# ---------------------------------------------------------------- golden rules
class Golden:
    def __init__(self, cfg: dict):
        self.key_group: dict[str, str] = {}
        self.order: dict[str, int] = {}
        for i, (group, keys) in enumerate(cfg["golden_keys"].items()):
            for k in keys:
                self.key_group[k] = group
                self.order[k] = i
        self.relations = cfg.get("golden_relations", [])
        self.anchors = set(cfg.get("road_anchor_keys", []))
        self.group_order = list(dict.fromkeys(self.key_group.values()))

    def is_golden_key(self, k: str) -> bool:
        return k in self.key_group

    def is_road(self, tags: dict) -> bool:
        return not self.anchors or any(k in self.anchors for k in tags)

    def relation_group(self, e: Element | None) -> str | None:
        if e is None or e.type != "relation":
            return None
        for rule in self.relations:
            ok = not rule.get("require_road") or self.is_road(e.tags)
            for k, allowed in rule["match"].items():
                if not ok:
                    break
                v = e.tags.get(k)
                if v is None or (allowed and v not in allowed):
                    ok = False
            if ok:
                return rule["group"]
        return None

    def golden_tags(self, tags: dict) -> dict:
        return {k: v for k, v in sorted(tags.items(), key=lambda kv: self.order.get(kv[0], 99)) if k in self.key_group}


def tag_diff(old: dict, new: dict) -> list[tuple[str, str, str | None, str | None]]:
    """[(op, key, old, new)] với op '+', '~', '-'."""
    out = []
    for k in sorted(set(old) | set(new)):
        a, b = old.get(k), new.get(k)
        if a == b:
            continue
        out.append(("+" if a is None else "-" if b is None else "~", k, a, b))
    return out


def fmt_diff(diff) -> str:
    parts = []
    for op, k, a, b in diff:
        if op == "+":
            parts.append(f"+{k}={b}")
        elif op == "-":
            parts.append(f"-{k}={a}")
        else:
            parts.append(f"~{k}: {a}→{b}")
    return "; ".join(parts)


class Change:
    """Thay đổi giữa 2 version liên tiếp (prev có thể None = tạo mới)."""

    def __init__(self, prev: Element | None, cur: Element, golden: Golden):
        self.prev, self.cur = prev, cur
        old_tags = prev.tags if prev is not None and prev.visible else {}
        new_tags = cur.tags if cur.visible else {}
        self.diff = tag_diff(old_tags, new_tags)
        road = golden.is_road(old_tags) or golden.is_road(new_tags)
        self.golden_diff = [d for d in self.diff if golden.is_golden_key(d[1])] if road else []
        self.groups = sorted({golden.key_group[d[1]] for d in self.golden_diff}, key=golden.group_order.index)
        self.created = prev is None or not prev.visible
        self.deleted = not cur.visible
        self.geom = False
        self.members = False
        if not self.created and not self.deleted:
            if cur.type == "way" and prev.nodes != cur.nodes:
                self.geom = True
            if cur.type == "node" and (prev.lat, prev.lon) != (cur.lat, cur.lon):
                self.geom = True
            if cur.type == "relation" and prev.members != cur.members:
                self.members = True
        rel_group = golden.relation_group(cur if cur.visible else None) or golden.relation_group(prev)
        ref_tags = new_tags or old_tags
        has_golden = road and any(golden.is_golden_key(k) for k in ref_tags)
        self.rel_group = rel_group
        if self.created or self.deleted:
            self.is_golden = has_golden or rel_group is not None
            if self.is_golden and not self.groups and has_golden:
                self.groups = sorted({golden.key_group[k] for k in ref_tags if golden.is_golden_key(k)}, key=golden.group_order.index)
        else:
            self.is_golden = bool(self.golden_diff) or (rel_group is not None and (bool(self.diff) or self.members)) \
                or (self.geom and cur.type == "way" and has_golden)
        if rel_group and self.is_golden and rel_group not in self.groups:
            self.groups.append(rel_group)
        if self.geom and cur.type == "way" and has_golden:
            self.groups.append("Hình học")
        if self.members and rel_group:
            self.groups.append("Thành viên relation")

    def action_text(self) -> str:
        if self.created:
            return "Tạo mới"
        if self.deleted:
            return "Xóa"
        parts = []
        if self.diff:
            parts.append("Sửa tag")
        if self.geom:
            parts.append("Sửa hình học" if self.cur.type == "way" else "Di chuyển node")
        if self.members:
            parts.append("Sửa thành viên relation")
        return ", ".join(parts) or "Sửa (không đổi tag)"

    def short(self, golden: Golden) -> str:
        if self.created:
            return "tạo mới " + fmt_kv(golden.golden_tags(self.cur.tags))
        if self.deleted:
            return "xóa"
        bits = [fmt_diff(self.golden_diff)] if self.golden_diff else []
        if self.geom:
            bits.append("hình học")
        if self.members:
            bits.append("thành viên relation")
        if not bits:
            bits.append("sửa tag khác" if self.diff else "không đổi tag")
        return "; ".join(bits)


def fmt_kv(tags: dict) -> str:
    return ", ".join(f"{k}={v}" for k, v in tags.items())


def suggestion(ch: Change, golden: Golden) -> str:
    cur, prev = ch.cur, ch.prev
    if ch.created:
        return f"Thêm mới {cur.type} ({fmt_kv(golden.golden_tags(cur.tags)) or ch.rel_group or ''})"
    if ch.deleted:
        tags = golden.golden_tags(prev.tags) if prev is not None else {}
        return f"Xem xét xóa {cur.type} ({fmt_kv(tags) or ch.rel_group or ''})"
    out = []
    for op, k, a, b in ch.golden_diff:
        if op == "+":
            out.append(f"Thêm {k}={b}")
        elif op == "-":
            out.append(f"Xóa {k} (đang là {a})")
        else:
            out.append(f"Cập nhật {k}: {a} → {b}")
    if ch.geom and "Hình học" in ch.groups:
        out.append(f"Cập nhật hình học (số node {len(prev.nodes)} → {len(cur.nodes)})")
    if ch.rel_group and (ch.members or ch.diff):
        out.append(f"Cập nhật relation {ch.rel_group}" + (" (thành viên)" if ch.members else ""))
    return "; ".join(out)


# ---------------------------------------------------------------- location
class Locator:
    def __init__(self, api: OsmApi, cfg: dict):
        self.api = api
        self.res = int(cfg["h3_resolution"])
        self.node_coords: dict[int, tuple[float, float]] = {}
        with open(ROOT / cfg["provinces_file"], encoding="utf-8") as f:
            gj = json.load(f)
        self.prov_geoms = [shape(ft["geometry"]) for ft in gj["features"]]
        self.prov_names = [ft["properties"].get("name", "") for ft in gj["features"]]
        self.tree = STRtree(self.prov_geoms)

    def remember(self, e: Element):
        if e.type == "node" and e.lat is not None:
            self.node_coords[e.id] = (e.lat, e.lon)

    def fetch_nodes(self, ids):
        missing = [str(i) for i in set(ids) if i not in self.node_coords]
        if not missing:
            return
        for ref, e in self.api.multi_fetch("node", missing).items():
            if e.visible and e.lat is not None:
                self.node_coords[e.id] = (e.lat, e.lon)
        # Node đã bị xóa: lấy tọa độ version cuối còn hiển thị.
        for ref in missing:
            nid = int(ref)
            if nid not in self.node_coords:
                for h in reversed(self.api.history("node", nid)):
                    if h.visible and h.lat is not None:
                        self.node_coords[nid] = (h.lat, h.lon)
                        break

    @staticmethod
    def sample(nodes: list) -> list:
        if not nodes:
            return []
        return list(dict.fromkeys([nodes[0], nodes[len(nodes) // 2], nodes[-1]]))

    def province(self, lat: float, lon: float) -> str:
        p = Point(lon, lat)
        for idx in self.tree.query(p):
            if self.prov_geoms[idx].covers(p):
                return self.prov_names[idx]
        return ""

    def cell(self, lat: float, lon: float) -> str:
        return h3.latlng_to_cell(lat, lon, self.res)


def representative_versions(hist: list[Element]) -> Element | None:
    for e in reversed(hist):
        if e.visible:
            return e
    return None


def locate(shown: dict[str, Element | None], api: OsmApi, loc: Locator) -> dict[str, tuple[float, float]]:
    """key -> (lat, lon) đại diện: node = tọa độ; way = TB node đầu/giữa/cuối; relation = node via / way đầu tiên."""
    way_refs = set()
    for s in shown.values():
        if s is not None and s.type == "relation" and not any(m[0] == "node" for m in s.members):
            way_refs.update(m[1] for m in s.members if m[0] == "way")
    way_cache: dict[int, Element] = {}
    if way_refs:
        for e in api.multi_fetch("way", [str(w) for w in way_refs]).values():
            way_cache[e.id] = e
    samples: dict[str, list] = {}
    for key, s in shown.items():
        sample = []
        if s is None:
            pass
        elif s.type == "node":
            if s.lat is not None:
                loc.node_coords.setdefault(s.id, (s.lat, s.lon))
                sample = [s.id]
        elif s.type == "way":
            sample = Locator.sample(s.nodes)
        else:
            via = [m[1] for m in s.members if m[0] == "node" and m[2] == "via"]
            nodes = via or [m[1] for m in s.members if m[0] == "node"]
            if nodes:
                sample = nodes[:1]
            else:
                for m in s.members:
                    if m[0] == "way" and m[1] in way_cache and way_cache[m[1]].nodes:
                        sample = Locator.sample(way_cache[m[1]].nodes)
                        break
        samples[key] = sample
    loc.fetch_nodes({n for s in samples.values() for n in s})
    out = {}
    for key, sample in samples.items():
        pts = [loc.node_coords[n] for n in sample if n in loc.node_coords]
        if pts:
            out[key] = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
    return out


# ---------------------------------------------------------------- main pipeline
def run(start: datetime, end: datetime, cfg: dict) -> tuple[list[dict], dict]:
    golden = Golden(cfg)
    api = OsmApi(cfg["osm_api"], cfg["user_agent"], float(cfg["request_interval_sec"]))
    aoi = load_aoi(cfg)
    loc = Locator(api, cfg)
    history_start = parse_dt(cfg["history_start"])
    stats = {"changesets": 0, "elements": 0, "candidates": 0, "golden": 0, "in_aoi": 0}

    log.info("Khoảng query: %s → %s", fmt_vn(start), fmt_vn(end))
    changesets = api.changesets(cfg["bbox"], start, end)
    cs_info = {c["id"]: c for c in changesets}
    stats["changesets"] = len(changesets)
    log.info("Có %d changeset", len(changesets))

    # 1) Tải nội dung từng changeset, gom version theo đối tượng.
    versions: dict[str, dict[int, tuple[str, Element]]] = defaultdict(dict)
    for i, cs in enumerate(changesets, 1):
        for action, e in api.changeset_download(cs["id"]):
            if not (start <= e.timestamp < end):
                continue
            loc.remember(e)
            versions[e.key][e.version] = (action, e)
        if i % 50 == 0:
            log.info("  đã tải %d/%d changeset", i, len(changesets))
    stats["elements"] = len(versions)
    log.info("Có %d đối tượng thay đổi", len(versions))

    # 2) Lấy version liền trước version đầu tiên trong khoảng (để so sánh) bằng multi-fetch.
    need_prev: dict[str, list[str]] = defaultdict(list)
    for key, vers in versions.items():
        first_v = min(vers)
        action, e = vers[first_v]
        if first_v <= 1:
            continue
        if e.type == "node" and action == "modify" and not e.tags:
            continue  # node không tag bị di chuyển: không phải thay đổi golden
        need_prev[e.type].append(f"{e.id}v{first_v - 1}")
    prev_cache: dict[str, Element] = {}
    for type_, refs in need_prev.items():
        log.info("Lấy %d version trước của %s", len(refs), type_)
        for ref, e in api.multi_fetch(type_, refs).items():
            prev_cache[f"{type_}/{e.id}"] = e

    # 3) Sơ lọc golden trên chuỗi version trong khoảng.
    candidates = []
    for key, vers in versions.items():
        chain = [vers[v][1] for v in sorted(vers)]
        prev = prev_cache.get(key)
        first = chain[0]
        if prev is None and first.version > 1 and not (first.type == "node" and not first.tags):
            prev = None  # thiếu version trước -> vẫn xét bằng history ở bước 4
            candidates.append(key)
            continue
        p = prev
        for cur in chain:
            if Change(p, cur, golden).is_golden:
                candidates.append(key)
                break
            p = cur
    stats["candidates"] = len(candidates)
    log.info("Có %d đối tượng nghi chạm golden, tải lịch sử...", len(candidates))

    # 4) Định vị ứng viên bằng dữ liệu đã có -> lọc AOI trước khi tải lịch sử (tiết kiệm request).
    pre_shown = {}
    for key in candidates:
        known = ([prev_cache[key]] if key in prev_cache else []) + [versions[key][v][1] for v in sorted(versions[key])]
        pre_shown[key] = representative_versions(known)
    coords = locate(pre_shown, api, loc)
    kept = [k for k in candidates if k not in coords or loc.cell(*coords[k]) in aoi]
    log.info("%d/%d ứng viên nằm trong AOI (hoặc chưa định vị được)", len(kept), len(candidates))

    # 5) Lịch sử đầy đủ cho ứng viên -> tính chính xác.
    records = []
    for i, key in enumerate(kept, 1):
        type_, id_ = key.split("/")
        vers = versions[key]
        if min(vers) == 1 and sorted(vers) == list(range(1, max(vers) + 1)):
            hist = [vers[v][1] for v in sorted(vers)]  # tạo mới trong khoảng: đã có đủ mọi version
        else:
            hist = api.history(type_, int(id_))
        if not hist:
            continue
        latest_v = max(vers)
        by_v = {h.version: h for h in hist}
        latest = by_v.get(latest_v) or vers[latest_v][1]
        window = [by_v[v] for v in sorted(by_v) if v in vers or (start <= by_v[v].timestamp < end)]
        changes = []
        for cur in window:
            changes.append(Change(by_v.get(cur.version - 1), cur, golden))
        golden_changes = [c for c in changes if c.is_golden]
        if not golden_changes:
            continue
        last = Change(by_v.get(latest.version - 1), latest, golden)
        main = last if last.is_golden else golden_changes[-1]
        hist_lines = []
        for h in hist:
            if h.timestamp >= history_start:
                c = Change(by_v.get(h.version - 1), h, golden)
                hist_lines.append(f"v{h.version} {h.timestamp.astimezone(VN_TZ):%d/%m/%Y} {h.user} (cs {h.changeset}): {c.short(golden)}")
        records.append({"key": key, "hist": hist, "latest": latest, "last": last, "main": main,
                        "changes": golden_changes, "history": "\n".join(hist_lines)})
        if i % 100 == 0:
            log.info("  lịch sử %d/%d", i, len(kept))
    stats["golden"] = len(records)

    # 6) Vị trí cuối cùng (theo version hiển thị gần nhất trong lịch sử) -> H3 / tỉnh.
    for r in records:
        r["shown"] = representative_versions(r["hist"])
    final = locate({r["key"]: r["shown"] for r in records if r["key"] not in coords}, api, loc)
    coords.update(final)
    rows = []
    for r in records:
        if r["key"] not in coords:
            log.warning("Không xác định được vị trí %s", r["key"])
            continue
        lat, lon = coords[r["key"]]
        cell = loc.cell(lat, lon)
        if cell not in aoi:
            continue
        rows.append(build_row(r, lat, lon, cell, loc.province(lat, lon), cs_info, golden, cfg))
    stats["in_aoi"] = len(rows)
    stats["api_calls"] = api.calls
    log.info("Kết quả: %s", stats)
    return rows, stats


def build_row(r, lat, lon, cell, province, cs_info, golden: Golden, cfg) -> dict:
    latest: Element = r["latest"]
    last: Change = r["last"]
    main: Change = r["main"]
    prev = main.prev
    groups = []
    for c in r["changes"]:
        for g in c.groups:
            if g not in groups:
                groups.append(g)
    if main.created:
        before, after = "", fmt_kv(golden.golden_tags(main.cur.tags))
    elif main.deleted:
        before, after = fmt_kv(golden.golden_tags(prev.tags)) if prev is not None else "", "(đã xóa)"
    else:
        keys = [d[1] for d in main.golden_diff]
        before = "; ".join(f"{k}={prev.tags.get(k, '(không có)')}" for k in keys)
        after = "; ".join(f"{k}={main.cur.tags.get(k, '(không có)')}" for k in keys)
        if main.geom and main.cur.type == "way":
            before = (before + "; " if before else "") + f"{len(prev.nodes)} node"
            after = (after + "; " if after else "") + f"{len(main.cur.nodes)} node"
    detail = fmt_diff(last.diff)
    if last.geom:
        detail = (detail + "; " if detail else "") + ("~hình học" if latest.type == "way" else "~vị trí")
    if last.members:
        detail = (detail + "; " if detail else "") + "~thành viên"
    shown = r["shown"]
    name = (shown.tags.get("name") if shown is not None else "") or ""
    change_type = "Delete" if not latest.visible else "Create" if latest.version == 1 else "Modify"
    cs = cs_info.get(latest.changeset, {})
    fmt = {"type": latest.type, "id": latest.id, "lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "changeset": latest.changeset}
    return {
        "object_key": r["key"],
        "osm_type": latest.type,
        "osm_id": latest.id,
        "name": name,
        "province": province,
        "h3": cell,
        "changeset": latest.changeset,
        "edited_at": latest.timestamp.isoformat(),
        "osm_user": latest.user,
        "version": latest.version,
        "history": r["history"],
        "cs_action": last.action_text(),
        "change_type": change_type,
        "change_group": "; ".join(groups),  # "; " vì tên nhóm có dấu phẩy (VD "Cầu, hầm")
        "tag_changes": detail,
        "before_value": before,
        "after_value": after,
        "suggestion": suggestion(main, golden),
        "link_osm_public": cfg["links"]["osm_public"].format(**fmt),
        "link_vosm": cfg["links"]["vosm_new" if change_type == "Create" else "vosm"].format(**fmt),
        "lat": round(lat, 7),
        "lon": round(lon, 7),
        "cs_comment": cs.get("comment", ""),
        "cs_source": cs.get("source", ""),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Bước 1 – Query changeset OSM Public")
    ap.add_argument("--start", help="Từ thời điểm (GMT+7), để trống = mốc sync thành công gần nhất")
    ap.add_argument("--end", help="Đến thời điểm (GMT+7), để trống = mốc 00:00 gần nhất theo lịch")
    ap.add_argument("--dry-run", action="store_true", help="Không ghi DB, xuất ra thư mục out/")
    ap.add_argument("--trigger", default="schedule")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = load_config()

    store = None
    if not args.dry_run:
        from .db import Store
        dsn = os.environ.get("SUPABASE_DB_URL")
        if not dsn:
            sys.exit("Thiếu biến môi trường SUPABASE_DB_URL (hoặc dùng --dry-run)")
        store = Store(dsn)

    end = parse_dt(args.end) if args.end else latest_slot(cfg)
    if args.start:
        start = parse_dt(args.start)
    else:
        last_end = store.last_success_end() if store else None
        start = last_end or end - timedelta(days=int(cfg["schedule"]["every_days"]))
    if start >= end:
        log.info("Đã đồng bộ đến %s, không có gì để chạy.", fmt_vn(end))
        return

    if store:
        store.mark_stale_runs()
    # Khoảng dài (VD backfill) được chia thành từng đoạn every_days ngày; mỗi đoạn ghi một lần chạy,
    # nên nếu job bị dừng giữa chừng thì lần sau tự tiếp tục từ đoạn đã xong.
    step = timedelta(days=int(cfg["schedule"]["every_days"]))
    windows, s = [], start
    while s < end:
        windows.append((s, min(s + step, end)))
        s += step
    for ws, we in windows:
        run_window(ws, we, cfg, store, args.trigger)


def run_window(start: datetime, end: datetime, cfg: dict, store, trigger: str):
    run_id = store.start_run(start, end, trigger) if store else None
    try:
        rows, stats = run(start, end, cfg)
        if store:
            ins, upd, skip = store.upsert_tasks(rows, run_id)
            stats.update(inserted=ins, overwritten=upd, skipped=skip)
            store.finish_run(run_id, "success", stats)
            log.info("Đã ghi DB: %d mới, %d ghi đè, %d bỏ qua", ins, upd, skip)
        else:
            out = ROOT / "out"
            out.mkdir(exist_ok=True)
            tag = f"{start:%Y%m%d%H%M}_{end:%Y%m%d%H%M}"
            with open(out / f"step1_{tag}.json", "w", encoding="utf-8") as f:
                json.dump({"stats": stats, "rows": rows}, f, ensure_ascii=False, indent=1)
            if rows:
                with open(out / f"step1_{tag}.csv", "w", encoding="utf-8-sig", newline="") as f:
                    w = csv.DictWriter(f, fieldnames=list(rows[0]))
                    w.writeheader()
                    w.writerows(rows)
            log.info("Đã ghi out/step1_%s.*", tag)
        with open(ROOT / "data" / "last_run.json", "w", encoding="utf-8") as f:
            json.dump({"window_start": start.isoformat(), "window_end": end.isoformat(),
                       "finished_at": datetime.now(VN_TZ).isoformat(), "stats": stats}, f, ensure_ascii=False, indent=1)
    except Exception as exc:
        if store:
            store.finish_run(run_id, "failed", {}, error=repr(exc)[:2000])
        raise


if __name__ == "__main__":
    main()
