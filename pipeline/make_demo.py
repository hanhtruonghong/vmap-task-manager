"""Tạo web/demo-data.json từ kết quả chạy thử mới nhất trong out/ (để xem giao diện ở chế độ DEMO)."""
from __future__ import annotations

import json
from datetime import datetime

from .common import ROOT, VN_TZ


def main():
    files = sorted((ROOT / "out").glob("step1_*.json"), key=lambda p: p.stat().st_mtime)
    if not files:
        raise SystemExit("Chưa có out/step1_*.json – hãy chạy pipeline.step1 --dry-run trước")
    src = json.loads(files[-1].read_text(encoding="utf-8"))
    last = json.loads((ROOT / "data" / "last_run.json").read_text(encoding="utf-8"))
    run = {"id": 1, "trigger": "manual", "status": "success", "window_start": last["window_start"],
           "window_end": last["window_end"], "finished_at": datetime.now(VN_TZ).isoformat(), "stats": src["stats"]}
    rows = [dict(r, run_id=1) for r in src["rows"]]
    out = ROOT / "web" / "demo-data.json"
    out.write_text(json.dumps({"rows": rows, "runs": [run]}, ensure_ascii=False), encoding="utf-8")
    print(f"{len(rows)} dòng -> {out}")


if __name__ == "__main__":
    main()
