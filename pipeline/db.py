"""Ghi kết quả Bước 1 vào Supabase Postgres (kết nối bằng SUPABASE_DB_URL, quyền service)."""
from __future__ import annotations

import json
from datetime import datetime

import psycopg

TICKET_COLS = [
    "object_key", "osm_type", "osm_id", "name", "province", "h3", "changeset", "edited_at", "osm_user",
    "version", "history", "cs_action", "change_type", "change_group", "tag_changes", "before_value",
    "after_value", "suggestion", "link_osm_public", "link_vosm", "lat", "lon", "cs_comment", "cs_source",
]


class Store:
    def __init__(self, dsn: str):
        # prepare_threshold=None: tương thích pooler của Supabase (transaction mode).
        self.conn = psycopg.connect(dsn, autocommit=True, prepare_threshold=None)

    def last_success_end(self) -> datetime | None:
        row = self.conn.execute("select max(window_end) from public.runs where status = 'success'").fetchone()
        return row[0] if row else None

    def mark_stale_runs(self):
        """Lần chạy bị dừng đột ngột (VD hết giờ GitHub Actions) vẫn ở trạng thái running -> đánh dấu failed."""
        self.conn.execute(
            "update public.runs set status = 'failed', error = 'Bị dừng giữa chừng', finished_at = now() "
            "where status = 'running' and started_at < now() - interval '6 hours'"
        )

    def start_run(self, start: datetime, end: datetime, trigger: str) -> int:
        return self.conn.execute(
            "insert into public.runs (trigger, window_start, window_end) values (%s, %s, %s) returning id",
            (trigger, start, end),
        ).fetchone()[0]

    def finish_run(self, run_id: int, status: str, stats: dict, error: str | None = None):
        self.conn.execute(
            "update public.runs set status = %s, stats = %s, error = %s, finished_at = now() where id = %s",
            (status, json.dumps(stats, ensure_ascii=False), error, run_id),
        )

    def upsert_tasks(self, rows: list[dict], run_id: int) -> tuple[int, int, int]:
        """Quy tắc:
        - Đối tượng đã có dòng CHƯA Claim -> ghi đè dòng đó bằng changeset mới nhất.
        - Đối tượng chỉ có dòng ĐÃ Claim -> tạo dòng mới (bỏ qua nếu dòng đã claim cùng version).
        - Đối tượng mới -> tạo dòng mới.
        """
        inserted = overwritten = skipped = 0
        sets = ", ".join(f"{c} = %({c})s" for c in TICKET_COLS)
        cols = ", ".join(TICKET_COLS + ["run_id"])
        vals = ", ".join(f"%({c})s" for c in TICKET_COLS + ["run_id"])
        with self.conn.transaction():
            for row in rows:
                params = dict(row, run_id=run_id)
                # Câu UPDATE có điều kiện claim = false: nếu ai đó vừa claim thì không ghi đè.
                cur = self.conn.execute(
                    f"""update public.tasks set {sets}, run_id = %(run_id)s, updated_at = now()
                        where id = (select id from public.tasks
                                    where object_key = %(object_key)s and claim = false
                                    order by id desc limit 1 for update)
                          and claim = false
                        returning id""",
                    params,
                )
                if cur.fetchone():
                    overwritten += 1
                    continue
                dup = self.conn.execute(
                    "select 1 from public.tasks where object_key = %s and version = %s and changeset = %s limit 1",
                    (row["object_key"], row["version"], row["changeset"]),
                ).fetchone()
                if dup:
                    skipped += 1
                    continue
                self.conn.execute(f"insert into public.tasks ({cols}) values ({vals})", params)
                inserted += 1
        return inserted, overwritten, skipped
