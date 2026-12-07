"""Tiện ích dùng chung: đọc config, múi giờ, lịch chạy."""
from __future__ import annotations

import gzip
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
VN_TZ = timezone(timedelta(hours=7))


def load_config() -> dict:
    with open(ROOT / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def parse_dt(value: str) -> datetime:
    """Nhận 'YYYY-MM-DD', 'YYYY-MM-DD HH:MM' hoặc ISO; không có múi giờ thì hiểu là GMT+7."""
    value = value.strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S%z", "%Y-%m-%d %H:%M%z", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(value.replace("Z", "+0000"), fmt)
            break
        except ValueError:
            continue
    else:
        dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=VN_TZ)
    return dt


def parse_osm_time(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def latest_slot(cfg: dict, now: datetime | None = None) -> datetime:
    """Mốc 00:00 GMT+7 gần nhất (<= now) theo lịch anchor_date + k * every_days."""
    now = now or datetime.now(VN_TZ)
    anchor = parse_dt(cfg["schedule"]["anchor_date"])
    every = int(cfg["schedule"]["every_days"])
    if now < anchor:
        # Trước ngày bắt đầu lịch: lấy mốc 00:00 của lịch lùi về trước.
        n = math.ceil((anchor - now) / timedelta(days=every))
        return anchor - timedelta(days=n * every)
    k = (now - anchor).days // every
    return anchor + timedelta(days=k * every)


def load_aoi(cfg: dict) -> set[str]:
    path = ROOT / cfg["aoi_file"]
    with gzip.open(path, "rt", encoding="ascii") as f:
        return {line.strip() for line in f if line.strip()}


def fmt_vn(dt: datetime | None) -> str:
    return dt.astimezone(VN_TZ).strftime("%d/%m/%Y %H:%M") if dt else ""
