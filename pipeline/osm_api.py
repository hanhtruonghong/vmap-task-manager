"""Client OSM API v0.6: giới hạn tốc độ, retry, parse XML."""
from __future__ import annotations

import logging
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import requests

from .common import parse_osm_time

log = logging.getLogger(__name__)


@dataclass
class Element:
    type: str            # node | way | relation
    id: int
    version: int
    changeset: int
    timestamp: datetime
    user: str
    visible: bool = True
    tags: dict = field(default_factory=dict)
    lat: float | None = None
    lon: float | None = None
    nodes: list = field(default_factory=list)      # way: danh sách node id
    members: list = field(default_factory=list)    # relation: [(type, ref, role)]

    @property
    def key(self) -> str:
        return f"{self.type}/{self.id}"


def parse_element(el: ET.Element) -> Element:
    e = Element(
        type=el.tag,
        id=int(el.get("id")),
        version=int(el.get("version", 0)),
        changeset=int(el.get("changeset", 0)),
        timestamp=parse_osm_time(el.get("timestamp")),
        user=el.get("user", ""),
        visible=el.get("visible", "true") != "false",
    )
    if el.get("lat") is not None:
        e.lat, e.lon = float(el.get("lat")), float(el.get("lon"))
    for child in el:
        if child.tag == "tag":
            e.tags[child.get("k")] = child.get("v")
        elif child.tag == "nd":
            e.nodes.append(int(child.get("ref")))
        elif child.tag == "member":
            e.members.append((child.get("type"), int(child.get("ref")), child.get("role", "")))
    return e


class OsmApi:
    def __init__(self, base: str, user_agent: str, interval: float = 0.5):
        self.base = base.rstrip("/")
        self.interval = interval
        self.session = requests.Session()
        self.session.headers["User-Agent"] = user_agent
        self._last = 0.0
        self.calls = 0

    def _get(self, path: str, params: dict | None = None, allow_missing: bool = False) -> ET.Element | None:
        url = f"{self.base}/{path.lstrip('/')}"
        for attempt in range(6):
            wait = self.interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            self.calls += 1
            try:
                r = self.session.get(url, params=params, timeout=120)
            except requests.RequestException as exc:
                log.warning("Lỗi mạng %s (%s), thử lại", url, exc)
                time.sleep(5 * (attempt + 1))
                continue
            if r.status_code == 200:
                return ET.fromstring(r.content)
            if r.status_code in (404, 410) and allow_missing:
                return None
            if r.status_code in (429, 500, 502, 503, 504, 509):
                delay = int(r.headers.get("Retry-After", 0)) or 10 * (attempt + 1)
                log.warning("HTTP %s cho %s, chờ %ss", r.status_code, url, delay)
                time.sleep(delay)
                continue
            r.raise_for_status()
        raise RuntimeError(f"OSM API thất bại sau nhiều lần thử: {url}")

    # ---- Changeset ----
    def changesets(self, bbox, start: datetime, end: datetime) -> list[dict]:
        """Mọi changeset đã đóng trong bbox, đóng sau `start` và tạo trước `end` (phân trang 100/lần)."""
        out: dict[int, dict] = {}
        upper = end
        while True:
            params = {
                "bbox": ",".join(str(x) for x in bbox),
                "time": f"{_iso(start)},{_iso(upper)}",
                "closed": "true",
                "limit": 100,
            }
            root = self._get("changesets", params)
            page = []
            for cs in root.findall("changeset"):
                tags = {t.get("k"): t.get("v") for t in cs.findall("tag")}
                info = {
                    "id": int(cs.get("id")),
                    "created_at": parse_osm_time(cs.get("created_at")),
                    "closed_at": parse_osm_time(cs.get("closed_at")) if cs.get("closed_at") else None,
                    "user": cs.get("user", ""),
                    "changes_count": int(cs.get("changes_count", 0)),
                    "comment": tags.get("comment", ""),
                    "source": tags.get("source", "") or tags.get("imagery_used", ""),
                }
                page.append(info)
                out[info["id"]] = info
            if len(page) < 100:
                break
            oldest = min(c["created_at"] for c in page)
            new_upper = oldest + timedelta(seconds=1)
            if new_upper >= upper:  # tránh vòng lặp khi nhiều changeset cùng giây
                new_upper = oldest
            upper = new_upper
            if upper <= start:
                break
        return sorted(out.values(), key=lambda c: c["id"])

    def changeset_download(self, cs_id: int) -> list[tuple[str, Element]]:
        root = self._get(f"changeset/{cs_id}/download", allow_missing=True)
        if root is None:
            return []
        result = []
        for action in root:  # create | modify | delete
            for el in action:
                result.append((action.tag, parse_element(el)))
        return result

    # ---- Element ----
    def history(self, type_: str, id_: int) -> list[Element]:
        root = self._get(f"{type_}/{id_}/history", allow_missing=True)
        if root is None:
            return []
        return sorted((parse_element(el) for el in root), key=lambda e: e.version)

    def multi_fetch(self, type_: str, refs: list[str]) -> dict[str, Element]:
        """refs: ['123', '456v2', ...] -> {'123': Element, '456v2': Element}. Bỏ qua phần tử lỗi."""
        out: dict[str, Element] = {}
        refs = list(dict.fromkeys(refs))
        for i in range(0, len(refs), 150):
            chunk = refs[i:i + 150]
            root = self._get(f"{type_}s", {f"{type_}s": ",".join(chunk)}, allow_missing=True)
            if root is None:
                # Có phần tử không tồn tại -> lấy từng cái.
                for ref in chunk:
                    r = self._get(f"{type_}s", {f"{type_}s": ref}, allow_missing=True)
                    if r is not None:
                        for el in r:
                            out[ref] = parse_element(el)
                continue
            by_id: dict[int, list[Element]] = {}
            for el in root:
                e = parse_element(el)
                by_id.setdefault(e.id, []).append(e)
            for ref in chunk:
                if "v" in ref:
                    id_, ver = ref.split("v")
                    match = [e for e in by_id.get(int(id_), []) if e.version == int(ver)]
                else:
                    match = by_id.get(int(ref), [])
                if match:
                    out[ref] = match[0]
        return out


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
