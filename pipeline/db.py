"""Ghi kết quả Bước 1 vào Supabase Postgres (kết nối bằng SUPABASE_DB_URL, quyền service)."""
from __future__ import annotations

import json
import re
from datetime import datetime
from urllib.parse import unquote

import logging

import psycopg

log = logging.getLogger(__name__)

_DSN_RE = re.compile(
    r"^postgres(?:ql)?://(?P<user>[^:@/]+)(?::(?P<password>.*))?@(?P<host>[^@/:]+)(?::(?P<port>\d+))?/(?P<dbname>[^?]+)",
)


def parse_dsn(dsn: str) -> dict:
    """Tách chuỗi postgresql://user:mật-khẩu@host:port/db thành từng phần.
    Mật khẩu được lấy tới dấu @ CUỐI CÙNG, nên mật khẩu chứa @ # / ? : vẫn đọc đúng
    mà không cần mã hóa URL (nếu người dùng đã mã hóa kiểu %40 thì tự giải mã)."""
    dsn = dsn.strip()
    m = _DSN_RE.match(dsn)
    if not m:
        raise ValueError("SUPABASE_DB_URL không đúng dạng postgresql://user:mật-khẩu@host:port/postgres")
    pw = m["password"] or ""
    if re.search(r"%[0-9A-Fa-f]{2}", pw):
        pw = unquote(pw)
    return {
        "user": unquote(m["user"]),
        "password": pw,
        "host": m["host"],
        "port": int(m["port"] or 5432),
        "dbname": m["dbname"],
    }

TICKET_COLS = [
    "object_key", "osm_type", "osm_id", "name", "province", "h3", "changeset", "edited_at", "osm_user",
    "version", "history", "cs_action", "change_type", "change_group", "tag_changes", "before_value",
    "after_value", "suggestion", "link_osm_public", "link_vosm", "lat", "lon", "cs_comment", "cs_source",
]


class Store:
    def __init__(self, dsn: str):
        # prepare_threshold=None: tương thích pooler của Supabase (transaction mode).
        self.conn = psycopg.connect(**parse_dsn(dsn), autocommit=True, prepare_threshold=None,
                                    sslmode="require", connect_timeout=30)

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
        if not rows:
            return 0, 0, 0
        try:
            return self._upsert_batched(rows, run_id)
        except Exception as e:  # an toàn: nếu cách gộp lỗi thì ghi từng dòng như cũ
            log.warning("Ghi gộp lỗi (%s), chuyển sang ghi từng dòng", e)
            return self._upsert_row_by_row(rows, run_id)

    def _upsert_batched(self, rows: list[dict], run_id: int) -> tuple[int, int, int]:
        """Cùng quy tắc nhưng mỗi dòng là 1 câu lệnh, gửi liên tục (pipeline) -> không chờ từng vòng mạng.
        Máy GitHub (Mỹ) ↔ Supabase (Singapore) ~0,2 s/vòng: ghi từng dòng 9.000 dòng mất gần 2 giờ."""
        types = dict(self.conn.execute(
            "select attname, format_type(atttypid, atttypmod) from pg_attribute "
            "where attrelid = 'public.tasks'::regclass and attnum > 0 and not attisdropped"
        ).fetchall())
        allc = TICKET_COLS + ["run_id"]
        p = {c: f"%({c})s::{types[c]}" for c in allc}
        sets = ", ".join(f"{c} = {p[c]}" for c in TICKET_COLS)
        sql = f"""
            with target as (
                select id from public.tasks
                where object_key = {p['object_key']} and claim = false
                order by id desc limit 1 for update
            ), upd as (
                update public.tasks t set {sets}, run_id = {p['run_id']}, updated_at = now()
                from target where t.id = target.id and t.claim = false
                returning 1
            ), ins as (
                insert into public.tasks ({", ".join(allc)})
                select {", ".join(p[c] for c in allc)}
                where not exists (select 1 from upd)
                  and not exists (select 1 from public.tasks
                                  where object_key = {p['object_key']} and version = {p['version']}
                                    and changeset = {p['changeset']})
                returning 1
            )
            select (select count(*) from upd), (select count(*) from ins)"""
        inserted = overwritten = skipped = 0
        params = [dict(r, run_id=run_id) for r in rows]
        with self.conn.transaction(), self.conn.cursor() as cur:
            cur.executemany(sql, params, returning=True)
            while True:
                u, i = cur.fetchone()
                if u:
                    overwritten += 1
                elif i:
                    inserted += 1
                else:
                    skipped += 1
                if not cur.nextset():
                    break
        return inserted, overwritten, skipped

    def _upsert_row_by_row(self, rows: list[dict], run_id: int) -> tuple[int, int, int]:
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
