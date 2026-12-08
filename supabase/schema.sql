-- =====================================================================
-- Task Manager – OSM Public -> VMAP (Bước 1)
-- Chạy toàn bộ file này 1 lần trong Supabase: SQL Editor -> New query -> Run.
-- Chạy lại được (idempotent).
-- =====================================================================

-- ---------- Bảng lần chạy ----------
create table if not exists public.runs (
  id            bigserial primary key,
  trigger       text not null default 'schedule',
  window_start  timestamptz not null,
  window_end    timestamptz not null,
  started_at    timestamptz not null default now(),
  finished_at   timestamptz,
  status        text not null default 'running' check (status in ('running','success','failed')),
  stats         jsonb not null default '{}'::jsonb,
  error         text
);

-- ---------- Bảng Task Manager ----------
create table if not exists public.tasks (
  id              bigserial primary key,
  object_key      text not null,              -- way/123
  -- Ticket (Bước 1 tự điền)
  osm_type        text not null,
  osm_id          bigint not null,
  name            text,
  province        text,
  h3              text,
  changeset       bigint,
  edited_at       timestamptz,
  osm_user        text,
  version         int,
  history         text,
  cs_action       text,
  change_type     text,
  change_group    text,
  tag_changes     text,
  before_value    text,
  after_value     text,
  suggestion      text,
  link_osm_public text,
  link_vosm       text,
  lat             double precision,
  lon             double precision,
  cs_comment      text,
  cs_source       text,
  run_id          bigint references public.runs(id) on delete set null,
  created_at      timestamptz not null default now(),
  updated_at      timestamptz not null default now(),
  -- Map Ops
  claim           boolean not null default false,
  mapops_name     text,
  mapops_email    text,
  mapops_start    timestamptz,
  mapops_end      timestamptz,
  action          text constraint tasks_action_check check (action in ('Modify','Delete','Create','Do Nothing')),
  mo_note         text,
  mo_changeset    text,
  mo_source       text,
  -- QC
  qc_check        boolean not null default false,
  qc_name         text,
  qc_email        text,
  qc_start        timestamptz,
  qc_end          timestamptz,
  qc_status       text check (qc_status in ('Accept','Reject','Recheck','Pending')),
  qc_note         text,
  qc_source       text
);
create index if not exists tasks_object_key_idx on public.tasks(object_key);
create index if not exists tasks_run_idx on public.tasks(run_id);

-- ---------- Bộ lọc riêng từng người ----------
create table if not exists public.user_prefs (
  user_id    uuid primary key references auth.users(id) on delete cascade,
  prefs      jsonb not null default '{}'::jsonb,
  updated_at timestamptz not null default now()
);

-- ---------- RLS ----------
alter table public.runs       enable row level security;
alter table public.tasks      enable row level security;
alter table public.user_prefs enable row level security;

drop policy if exists runs_read on public.runs;
create policy runs_read on public.runs for select to authenticated using (true);

drop policy if exists tasks_read on public.tasks;
create policy tasks_read on public.tasks for select to authenticated using (true);
-- Không có policy insert/update/delete cho tasks: người dùng chỉ sửa qua các hàm RPC bên dưới.

drop policy if exists prefs_select on public.user_prefs;
drop policy if exists prefs_insert on public.user_prefs;
drop policy if exists prefs_update on public.user_prefs;
create policy prefs_select on public.user_prefs for select to authenticated using (user_id = auth.uid());
create policy prefs_insert on public.user_prefs for insert to authenticated with check (user_id = auth.uid());
create policy prefs_update on public.user_prefs for update to authenticated using (user_id = auth.uid()) with check (user_id = auth.uid());

revoke all on public.tasks, public.runs, public.user_prefs from anon;
grant select on public.tasks, public.runs to authenticated;
grant select, insert, update on public.user_prefs to authenticated;

-- ---------- Hàm tiện ích ----------
create or replace function public.tm_email() returns text
language sql stable as $$ select lower(coalesce(auth.jwt() ->> 'email', '')) $$;

create or replace function public.tm_name() returns text
language sql stable as $$ select split_part(public.tm_email(), '@', 1) $$;

create or replace function public.tm_require_login() returns void
language plpgsql stable as $$
begin
  if auth.uid() is null or public.tm_email() = '' then
    raise exception 'Bạn cần đăng nhập';
  end if;
end $$;

-- ---------- Map Ops ----------
-- Tick/bỏ tick Claim. Tick: tự điền mapops_name + Ngày thực hiện. Hai người không claim trùng được.
create or replace function public.claim_task(p_id bigint, p_claim boolean)
returns public.tasks language plpgsql security definer set search_path = public as $$
declare r public.tasks;
begin
  perform tm_require_login();
  if p_claim then
    update tasks set claim = true, mapops_name = tm_name(), mapops_email = tm_email(),
                     mapops_start = now(), mapops_end = null, updated_at = now()
     where id = p_id and claim = false returning * into r;
    if not found then raise exception 'Task này đã được người khác Claim'; end if;
  else
    update tasks set claim = false, mapops_name = null, mapops_email = null, mapops_start = null,
                     mapops_end = null, action = null, updated_at = now()
     where id = p_id and claim = true and mapops_email = tm_email() and qc_check = false
     returning * into r;
    if not found then raise exception 'Chỉ người đã Claim mới bỏ Claim được (và task chưa được QC)'; end if;
  end if;
  return r;
end $$;

-- Chọn Action: tự điền Ngày kết thúc (bỏ chọn -> xóa Ngày kết thúc).
create or replace function public.set_action(p_id bigint, p_action text)
returns public.tasks language plpgsql security definer set search_path = public as $$
declare r public.tasks;
begin
  perform tm_require_login();
  if p_action = '' then p_action := null; end if;
  update tasks set action = p_action,
                   mapops_end = case when p_action is null then null else now() end,
                   updated_at = now()
   where id = p_id and claim = true and mapops_email = tm_email() and qc_check = false
   returning * into r;
  if not found then raise exception 'Chỉ người đã Claim mới chọn Action được (và task chưa được QC)'; end if;
  return r;
end $$;

-- Sửa cột Map Ops do người dùng tự điền: mo_note | mo_changeset | mo_source.
create or replace function public.update_mapops_field(p_id bigint, p_field text, p_value text)
returns public.tasks language plpgsql security definer set search_path = public as $$
declare r public.tasks;
begin
  perform tm_require_login();
  if p_field not in ('mo_note', 'mo_changeset', 'mo_source') then
    raise exception 'Cột không hợp lệ: %', p_field;
  end if;
  execute format('update public.tasks set %I = $1, updated_at = now()
                  where id = $2 and claim = true and mapops_email = $3 returning *', p_field)
     into r using nullif(p_value, ''), p_id, tm_email();
  if r.id is null then raise exception 'Chỉ người đã Claim mới sửa được cột Map Ops'; end if;
  return r;
end $$;

-- ---------- QC ----------
-- Tick/bỏ tick QC_check. Tick: tự điền QC_name + Ngày thực hiện QC. Cần Map Ops đã chọn Action.
create or replace function public.qc_check_task(p_id bigint, p_check boolean)
returns public.tasks language plpgsql security definer set search_path = public as $$
declare r public.tasks;
begin
  perform tm_require_login();
  if p_check then
    update tasks set qc_check = true, qc_name = tm_name(), qc_email = tm_email(),
                     qc_start = now(), qc_end = null, updated_at = now()
     where id = p_id and qc_check = false and claim = true and action is not null
     returning * into r;
    if not found then raise exception 'Không QC được: task chưa có Action hoặc đã có người QC'; end if;
  else
    update tasks set qc_check = false, qc_name = null, qc_email = null, qc_start = null,
                     qc_end = null, qc_status = null, updated_at = now()
     where id = p_id and qc_check = true and qc_email = tm_email() returning * into r;
    if not found then raise exception 'Chỉ người đã QC_check mới bỏ tick được'; end if;
  end if;
  return r;
end $$;

-- Chọn QC Status: tự điền Ngày kết thúc QC.
create or replace function public.set_qc_status(p_id bigint, p_status text)
returns public.tasks language plpgsql security definer set search_path = public as $$
declare r public.tasks;
begin
  perform tm_require_login();
  if p_status = '' then p_status := null; end if;
  update tasks set qc_status = p_status,
                   qc_end = case when p_status is null then null else now() end,
                   updated_at = now()
   where id = p_id and qc_check = true and qc_email = tm_email() returning * into r;
  if not found then raise exception 'Chỉ người đã QC_check mới chọn QC Status được'; end if;
  return r;
end $$;

-- Sửa cột QC do người dùng tự điền: qc_note | qc_source.
create or replace function public.update_qc_field(p_id bigint, p_field text, p_value text)
returns public.tasks language plpgsql security definer set search_path = public as $$
declare r public.tasks;
begin
  perform tm_require_login();
  if p_field not in ('qc_note', 'qc_source') then
    raise exception 'Cột không hợp lệ: %', p_field;
  end if;
  execute format('update public.tasks set %I = $1, updated_at = now()
                  where id = $2 and qc_check = true and qc_email = $3 returning *', p_field)
     into r using nullif(p_value, ''), p_id, tm_email();
  if r.id is null then raise exception 'Chỉ người đã QC_check mới sửa được cột QC'; end if;
  return r;
end $$;

-- Chỉ người đã đăng nhập được gọi các hàm sửa dữ liệu.
revoke execute on function public.claim_task(bigint, boolean), public.set_action(bigint, text),
  public.update_mapops_field(bigint, text, text), public.qc_check_task(bigint, boolean),
  public.set_qc_status(bigint, text), public.update_qc_field(bigint, text, text) from public, anon;
grant execute on function public.claim_task(bigint, boolean), public.set_action(bigint, text),
  public.update_mapops_field(bigint, text, text), public.qc_check_task(bigint, boolean),
  public.set_qc_status(bigint, text), public.update_qc_field(bigint, text, text) to authenticated;

-- ---------- Realtime: cập nhật bảng ngay khi người khác thao tác ----------
do $$
begin
  if not exists (select 1 from pg_publication_tables
                 where pubname = 'supabase_realtime' and schemaname = 'public' and tablename = 'tasks') then
    alter publication supabase_realtime add table public.tasks;
  end if;
  if not exists (select 1 from pg_publication_tables
                 where pubname = 'supabase_realtime' and schemaname = 'public' and tablename = 'runs') then
    alter publication supabase_realtime add table public.runs;
  end if;
end $$;
