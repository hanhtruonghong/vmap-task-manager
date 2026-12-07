# Task Manager – Đồng bộ OSM Public → VMAP (Bước 1)

Công cụ tự động hóa **Bước 1 – Query** của quy trình *"Quy trình cập nhật dữ liệu từ OSM Public sang VMAP (manual)"*:

- Cứ **2 ngày một lần, lúc 00:00 (GMT+7)**, hệ thống tự lấy các changeset OSM Public trong lãnh thổ Việt Nam
  (lọc theo ô H3 res 8 của `vietnam_h3_res8.geojson`), chỉ giữ thay đổi chạm **golden tag / golden relation**,
  rồi đổ vào bảng Task Manager.
- Người dùng mở link web (chỉ cần trình duyệt), đăng nhập bằng email + mật khẩu
  (lần đầu bấm "Tạo tài khoản" để tự đặt mật khẩu), rồi xử lý task:
  - Map Ops tick **Claim** → tự điền `mapops_name` (phần trước @ của email) và *Ngày thực hiện*; chọn **Action** → tự điền *Ngày kết thúc*.
  - QC tick **QC_check** → tự điền `QC_name` và *Ngày thực hiện QC*; chọn **QC Status** → tự điền *Ngày kết thúc QC*.
  - Note / Changeset / Source / QC Note do người dùng tự nhập (ô nền vàng = ô bạn được sửa).
- Mọi cột đều lọc được (ô lọc dưới tiêu đề). **Bộ lọc lưu riêng theo tài khoản**, người khác không bị ảnh hưởng.
- Bảng thống kê ngay trên trang (tất cả hoặc theo bộ lọc của bạn). Bấm một dòng thống kê để lọc nhanh.

## Kiến trúc (không cần bật máy chủ nào)

| Thành phần | Dịch vụ (miễn phí) | Vai trò |
|---|---|---|
| Job Bước 1 | GitHub Actions | Chạy `pipeline/step1.py` lúc 00:00 GMT+7, ghi vào Supabase |
| Cơ sở dữ liệu + đăng nhập | Supabase (Postgres, Auth, Realtime) | Lưu task, lần chạy, bộ lọc từng người; tài khoản email + mật khẩu |
| Giao diện | GitHub Pages | Trang web tĩnh, link cố định `https://<tài-khoản>.github.io/<repo>/` |

## Cấu trúc thư mục

```
config.yaml                 golden tag, lịch chạy, mẫu link…
data/aoi_h3_res8.txt.gz     406.739 ô H3 trích từ vietnam_h3_res8.geojson
data/vn_provinces.geojson   ranh giới 34 tỉnh/thành (OSM admin_level=4)
pipeline/step1.py           Bước 1
pipeline/prepare_data.py    tạo lại 2 file data ở trên
supabase/schema.sql         bảng, phân quyền (RLS), hàm Claim/QC
web/                        giao diện
.github/workflows/          lịch chạy Bước 1 + deploy giao diện
```

## Cài đặt lần đầu (người quản trị, ~30 phút)

### 1. Supabase
1. Tạo tài khoản tại https://supabase.com → **New project** (region Singapore).
2. **SQL Editor → New query**: dán toàn bộ `supabase/schema.sql` → **Run**.
3. **Authentication → Sign In / Providers**: bật *Allow new users to sign up*, **tắt *Confirm email***
   (để người dùng tạo tài khoản bằng email + mật khẩu là vào được ngay, không cần gửi mail).
4. **Authentication → URL Configuration**: *Site URL* = link GitHub Pages (bước 2).
5. Ghi lại: **Project URL**, **anon public key** (Project Settings → API Keys → Legacy) và
   **connection string** (Connect → Direct → *Session pooler*, dạng `postgresql://postgres.xxx:[MẬT KHẨU]@aws-0-ap-southeast-1.pooler.supabase.com:5432/postgres`).
   Mật khẩu chứa ký tự đặc biệt (kể cả `@`) vẫn dùng được, không cần mã hóa.

> Lưu ý bảo mật: vì không xác nhận email, về nguyên tắc ai cũng có thể đăng ký bằng email của người khác.
> Quản trị xem danh sách tài khoản ở **Authentication → Users** và xóa tài khoản lạ. Người quên mật khẩu:
> quản trị xóa tài khoản đó trong **Users**, người dùng bấm "Tạo tài khoản" lại (các task đã làm vẫn giữ tên).
> Muốn quay lại đăng nhập bằng mã OTP qua email thì cần cấu hình SMTP (Brevo/Resend/Gmail App Password) và bật lại *Confirm email*.

### 2. GitHub
1. Tạo repo **public** (VD `vmap-task-manager`), đẩy toàn bộ thư mục này lên nhánh `main`.
2. **Settings → Secrets and variables → Actions**:
   - *Secrets*: `SUPABASE_DB_URL` = connection string ở trên.
   - *Variables*: `SUPABASE_URL` = Project URL, `SUPABASE_ANON_KEY` = anon key.
3. **Settings → Pages → Source: GitHub Actions**.
4. **Actions → Deploy giao diện Task Manager → Run workflow** → nhận link trang web.
5. **Actions → Bước 1 → Run workflow**, điền `start = 2026-11-01 00:00` để lấy dữ liệu từ đầu tháng 11.
   Khoảng dài được chia thành từng đoạn 2 ngày, mỗi đoạn mất khoảng 30–60 phút trên GitHub. Nếu job chạm giới hạn
   6 giờ của GitHub, bấm **Run workflow** lần nữa với `start` để trống, job sẽ chạy tiếp từ đoạn cuối đã xong.
   Các kỳ sau chạy tự động (mỗi kỳ 2 ngày ≈ 30–60 phút, dữ liệu thường có đủ vào khoảng 01:00–02:00).

> Khóa anon được phép công khai (bị giới hạn bởi RLS). `SUPABASE_DB_URL` là bí mật, chỉ để trong GitHub Secrets.

## Lịch chạy

- GitHub chạy workflow mỗi ngày lúc 17:00 UTC (00:00 GMT+7). Script so với `schedule.anchor_date` / `every_days`
  trong `config.yaml`: chỉ chạy khi đến kỳ 2 ngày, và **tự chạy bù** nếu một kỳ bị lỡ.
- Khoảng query luôn là `[mốc đồng bộ thành công gần nhất, mốc 00:00 của kỳ]`, nên GitHub có trễ vài phút
  đến khoảng 1 giờ thì dữ liệu vẫn đúng mốc.
- Chạy tay / chạy lại một khoảng: **Actions → Bước 1 → Run workflow** (nhập `start`, `end`).

## Quy tắc ghi dữ liệu

- Một dòng cho mỗi đối tượng (way/node/relation), lấy **version mới nhất** trong kỳ.
- Đối tượng đã có dòng **chưa Claim** → kỳ mới **ghi đè** dòng đó bằng changeset mới nhất.
- Đối tượng đã được **Claim** → kỳ mới **tạo dòng mới** cho changeset mới nhất.
- Lọc golden: diff chạm golden key, hoặc relation thuộc golden relation, hoặc way có golden key bị đổi hình học (node list).
  Node không tag bị kéo (không đổi tag) không tính.
- Link OSM public = OSMCha của changeset. Link VOSM = đối tượng trên `osm.vmaps.vn`
  (ID trùng OSM public); đối tượng mới tạo thì mở bản đồ tại vị trí.

## Quy tắc thao tác

| Thao tác | Ai làm được | Tự điền |
|---|---|---|
| Tick Claim | Mọi người (task chưa ai claim) | mapops_name, Ngày thực hiện |
| Bỏ Claim | Người đã claim, khi task chưa được QC | xóa Action + ngày |
| Chọn Action | Người đã claim, khi task chưa được QC | Ngày kết thúc |
| Note / Changeset / Source (Map Ops) | Người đã claim | — |
| Tick QC_check | Mọi người, khi task đã có Action và chưa ai QC | QC_name, Ngày thực hiện QC |
| Chọn QC Status | Người đã QC_check | Ngày kết thúc QC |
| QC Note / Source (QC) | Người đã QC_check | — |

Các luật này được kiểm tra trên máy chủ (hàm SQL trong `supabase/schema.sql`), không chỉ trên giao diện.

## Sửa cấu hình

- Thêm/bớt golden tag: sửa `golden_keys` / `golden_relations` trong `config.yaml`, commit lên `main`.
- Đổi lịch: `schedule.anchor_date`, `schedule.every_days`.
- Tạo lại dữ liệu tĩnh (khi có file AOI mới, đặt vào `data/vietnam_h3_res8.geojson`):
  ```powershell
  .\.venv\Scripts\python.exe -m pipeline.prepare_data
  ```

## Chạy thử trên máy (không cần Supabase)

```powershell
.\.venv\Scripts\python.exe -m pipeline.step1 --start "2026-12-06 00:00" --end "2026-12-07 00:00" --dry-run
.\.venv\Scripts\python.exe -m pipeline.make_demo
.\.venv\Scripts\python.exe -m http.server 8765 -d web
```
Mở http://localhost:8765 → chế độ DEMO (dữ liệu từ lần chạy thử, lưu trong trình duyệt; mã OTP nhập 6 số bất kỳ).
