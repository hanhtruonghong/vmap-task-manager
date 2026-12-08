-- Thêm lựa chọn "Do Nothing" cho cột Action (Map Ops).
-- Chạy trong SQL Editor của Supabase khi KHÔNG có job Bước 1 đang chạy (lệnh khóa bảng tasks trong chốc lát).
do $$
declare c text;
begin
  -- Ràng buộc cũ không đặt tên -> tìm theo nội dung rồi xóa.
  for c in select conname from pg_constraint
           where conrelid = 'public.tasks'::regclass and contype = 'c'
             and pg_get_constraintdef(oid) like '%action%Modify%'
  loop
    execute format('alter table public.tasks drop constraint %I', c);
  end loop;
end $$;

alter table public.tasks add constraint tasks_action_check
  check (action in ('Modify','Delete','Create','Do Nothing'));
