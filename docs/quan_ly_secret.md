# Quản lý secret và sao lưu

Viết 2026-12-17 theo nhận xét phản biện Nhóm 61, ý d2 (*"quản lý secret, sao lưu"*). Phiếu việc: P1 (secret) và P2 (sao lưu).
Cài đặt trên VM: `deploy/vm/README_vm.md`.

## 1. Nguyên tắc

- Secret **không bao giờ** nằm trong git. Chỉ có tên biến trong `.env.airflow.example`; giá trị nằm trong các file
  `.env.*.local` đã gitignore, trong Streamlit Cloud secrets hoặc trong Neon.
- `docker-compose.airflow.yml` không có giá trị mặc định cho secret. Thiếu biến nào thì `compose` dừng ngay
  (`${VAR:?…}`), không lặng lẽ chạy với `admin/admin` như trước 2026-12-17.
- Compose chỉ lấy biến cho `${…}` từ môi trường shell, file `.env` của thư mục project, hoặc `--env-file`.
  Nó **không** lấy từ khóa `env_file:` trong compose. Vì vậy mọi lệnh đều phải có `--env-file`:

  ```
  docker compose --env-file .env.airflow.local -f docker-compose.airflow.yml <lệnh>
  ```

  Trên VM, lệnh tắt `dc` đã kèm sẵn.
- Trên VM, `.env.airflow.local` có quyền `600`, chủ là user `retail`. `deploy/vm/cai_dat.sh` tự đặt lại quyền mỗi lần chạy.
- Pipeline dùng service principal OAuth M2M, không dùng PAT cá nhân.
- Không dán secret vào chat với Claude hay vào tài liệu.
- Mật khẩu nằm trong URL kết nối (`AIRFLOW_DB_PASSWORD`) chỉ dùng chữ và số. Sinh bằng `openssl rand -hex 32`, vì `@ / : $` làm hỏng URL.

## 2. Bảng secret

| Secret | Dùng cho | Nơi giữ | Ai/cái gì đọc | Cách thay |
|---|---|---|---|---|
| `RETAIL_PIPELINE_CLIENT_ID/SECRET` | SP `retail-pipeline-writer`: ghi bảng, `retail_control`, Volume (cả bản sao lưu) | `.env.airflow.local` trên VM (600) | container Airflow trên VM | §4.1. **Secret hiện tại hết hạn 2027-01-13** (`docs/automation_batch.md`): thay trước ngày đó |
| `RETAIL_APP_DBX_CLIENT_ID/SECRET` | SP `retail-web-ro`: app public đọc bản active; pipeline dùng để kiểm quyền đọc ở stage validate | `.env.airflow.local` trên VM; Streamlit Cloud secrets (`DATABRICKS_CLIENT_ID/SECRET`); `.env.streamlit_cloud.local` máy PM | app public, container Airflow | §4.1, đổi **cùng lúc** ở VM và Streamlit Cloud rồi Reboot app |
| `RETAIL_AI_DBX_CLIENT_ID/SECRET` | SP `retail-ai-ro`: chat AI | `.env.airflow.local` trên VM; Streamlit Cloud secrets; `.env.ai.local` máy PM | chat AI, container Airflow | §4.1, như trên |
| Khóa DeepSeek (`sk-…`) | LLM của chat | Streamlit Cloud secrets; `.env.ai.local` máy PM | app | Tạo khóa mới trên trang DeepSeek → dán vào Streamlit secrets → Reboot → xóa khóa cũ. Không có trên VM |
| URL Neon của app (`[app_db] url`) | tài khoản đăng nhập, nhật ký truy cập | Streamlit Cloud secrets | app | Neon Console → Roles → Reset password → dán URL mới → Reboot app |
| `RETAIL_AUTH_BACKUP_DSN` | `pg_dump` DB tài khoản (user chỉ đọc `retail_backup_ro`) | `.env.airflow.local` trên VM | DAG `sao_luu_hang_ngay` | §5: đổi mật khẩu role trên Neon → sửa env → `dc up -d` |
| `RETAIL_AIRFLOW_ADMIN_USER/PASSWORD` | đăng nhập giao diện Airflow | `.env.airflow.local` trên VM → `passwords.json` (600) trong volume `airflow-logs` | Airflow api-server | §4.2 |
| `AIRFLOW_JWT_SECRET` | ký token của api-server Airflow | `.env.airflow.local` trên VM | Airflow | §4.2; mọi phiên đăng nhập bị thoát |
| `AIRFLOW_DB_PASSWORD` | user `airflow` của Postgres metadata | `.env.airflow.local` trên VM; trong chính DB | Airflow, DAG sao lưu | §4.3, phải đổi trong DB **trước** |
| Khóa SSH vào máy EC2 (key pair `.pem`) | quản trị máy | file `.pem` trên máy PM (chỉ user PM đọc được); `/home/ubuntu/.ssh/authorized_keys` trên máy | PM | Tạo key pair mới trên EC2 Console → SSH bằng khóa cũ, thêm public key mới vào `authorized_keys` → thử SSH bằng khóa mới → xóa dòng khóa cũ và xóa key pair cũ trên Console |
| Bản sao lưu (có hash mật khẩu, nhật ký truy cập) | khôi phục | `backups/` trên VM (700, uid 50000); Volume `pipeline_landing.backups` | root trên VM; SP pipeline và admin catalog | Không chép ra ngoài hai nơi này. Không commit (`/backups/` đã gitignore) |

`DATABRICKS_HOST`, `DATABRICKS_WAREHOUSE_ID` và tên catalog/Volume là cấu hình, không phải secret. Chúng vẫn nằm trong file env cho gọn.

## 3. Quét secret trong repo

```
.venv/Scripts/python.exe -X utf8 scripts/ops/kiem_secret.py      # máy PM
python3 scripts/ops/kiem_secret.py                               # nơi khác có git
```

- Quét mọi file git đang theo dõi; file chưa `git add` không được quét.
- Các mẫu tìm:
  - token Databricks `dapi…` và secret OAuth `dose…`;
  - `client_secret` gán chuỗi hằng;
  - khóa `sk-…`;
  - chuỗi kết nối Postgres có mật khẩu thật (bỏ qua `${…}`, `<…>`);
  - khóa riêng PEM.
- Có kết quả thì chỉ in `file:dòng: loại`, **không in giá trị**, và thoát mã 1. Sạch thì thoát 0.
- Ngoại lệ đã xét nằm trong `CHO_PHEP` của script, mỗi mục kèm lý do. Hiện có một ngoại lệ: Postgres metadata của bộ Airflow
  thử tổng duyệt (`scripts/ops/tong_duyet.compose.yml`), chỉ chạy trong mạng Docker trên máy PM.
- Chạy trước mỗi lần commit/PR. Gặp secret thật thì **thay secret trước** (§4), rồi mới xóa khỏi file.
  Secret đã vào lịch sử git coi như đã lộ.

## 4. Thay secret

### 4.1. Secret của service principal Databricks

1. Databricks → **Settings** → **Identity and access** → **Service principals** → chọn SP → **Secrets** → **Generate secret**.
   Chép `secret` một lần, ID không đổi.
2. Trên VM: `sudo -iu retail` → `cd ~/retail-analytics` → `nano .env.airflow.local`, sửa đúng biến `*_CLIENT_SECRET`.
3. `dc up -d airflow-api airflow-scheduler airflow-dag-processor` để tạo lại container và nhận biến mới.
4. Kiểm đăng nhập được, ví dụ lệnh `history` ở `deploy/vm/README_vm.md` bước 9.
   SP của app hoặc chat thì kiểm app public sau khi sửa Streamlit secrets và Reboot.
5. Quay lại trang **Secrets** của SP, **xóa secret cũ**.

### 4.2. Tài khoản và JWT của Airflow

Sửa `RETAIL_AIRFLOW_ADMIN_USER`/`RETAIL_AIRFLOW_ADMIN_PASSWORD` hoặc `AIRFLOW_JWT_SECRET` trong `.env.airflow.local`, rồi chạy `dc up -d`.
`airflow-init` chạy lại và ghi lại `passwords.json`; api-server được tạo lại.

### 4.3. Mật khẩu Postgres metadata (`AIRFLOW_DB_PASSWORD`)

`POSTGRES_PASSWORD` chỉ có tác dụng khi volume `airflow-metadata` còn trống. Volume đã có dữ liệu thì phải đổi trong DB trước:

```
dc exec airflow-db psql -U airflow -d airflow       # trong container: kết nối qua socket, không hỏi mật khẩu
\password airflow                                   # gõ mật khẩu mới hai lần (không lưu vào lịch sử shell)
\q
```

Sau đó sửa `AIRFLOW_DB_PASSWORD` trong env và chạy `dc up -d`.

**Máy PM, lần đầu dùng compose mới (từ 2026-12-17).** Volume `airflow-metadata` trên máy PM tạo từ trước với mật khẩu cũ
(`airflow`). Thêm `AIRFLOW_DB_PASSWORD` vào `D:\retail-analytics\.env.airflow.local` rồi đổi trong DB như trên, chỉ bật DB:

```
docker compose --env-file .env.airflow.local -f docker-compose.airflow.yml up -d airflow-db
docker compose --env-file .env.airflow.local -f docker-compose.airflow.yml exec airflow-db psql -U airflow -d airflow
```

Cách khác: tạm đặt `AIRFLOW_DB_PASSWORD=airflow` trên máy PM. Cách này chỉ chấp nhận được vì Airflow của PM bind `127.0.0.1`.

Thêm ba biến còn lại vào file env của máy PM: `RETAIL_AIRFLOW_ADMIN_USER`, `AIRFLOW_JWT_SECRET`, `RETAIL_AIRFLOW_ADMIN_PASSWORD`.
Trước đây compose đặt cứng mật khẩu admin là `admin`, kể cả khi file env có giá trị khác.

### 4.4. Lịch thay

| Khi nào | Việc |
|---|---|
| Trước 2027-01-13 | Thay secret SP pipeline (§4.1), vì secret hiện tại hết hạn ngày đó. Hai SP reader kiểm ngày hết hạn trong trang Secrets |
| Có người rời nhóm hoặc nghi lộ | Thay mọi secret người đó từng thấy, ngay |
| Mỗi lần `kiem_secret.py` bắt được | Thay secret đó, rồi xóa khỏi file |

## 5. Sao lưu

### 5.1. User chỉ đọc trên Neon cho `RETAIL_AUTH_BACKUP_DSN`

1. Neon Console → project của app → **Roles** → **New role** `retail_backup_ro`. Neon tự sinh mật khẩu; chép một lần.
2. **SQL Editor**, database của app (thường là `neondb`):

   ```sql
   GRANT CONNECT ON DATABASE neondb TO retail_backup_ro;
   GRANT USAGE ON SCHEMA app_auth TO retail_backup_ro;
   GRANT SELECT ON ALL TABLES IN SCHEMA app_auth TO retail_backup_ro;
   GRANT SELECT ON ALL SEQUENCES IN SCHEMA app_auth TO retail_backup_ro;
   ```

   App tạo thêm bảng mới trong `app_auth` thì chạy lại hai lệnh `GRANT SELECT ON ALL …`.
3. **Connect** → chọn role `retail_backup_ro` → **tắt Connection pooling**: `pg_dump` cần endpoint trực tiếp; host có
   `-pooler` thì `sao_luu.py` từ chối. Chuỗi có dạng `postgresql://retail_backup_ro:<mật khẩu>@ep-….aws.neon.tech/neondb?sslmode=require`.
   Dán vào `RETAIL_AUTH_BACKUP_DSN` trên VM.
4. **Point-in-time restore của Neon: PM kiểm, chưa kiểm (2026-12-17).** Neon Console → **Settings** của project → mục giữ lịch sử
   / restore window. Ghi gói đang dùng và số ngày vào bảng dưới. Bản dump hằng ngày của DAG là lớp thứ hai, không phụ thuộc gói Neon.

| Ngày kiểm | Gói Neon | Restore window | Người kiểm |
|---|---|---|---|
| (chưa kiểm) | | | |

### 5.2. DAG `sao_luu_hang_ngay`

- Chạy 09:15 Asia/Ho_Chi_Minh, sau lượt 08:00 của pipeline (đổi 2026-12-17 từ 07:00: máy EC2 chỉ bật từ 07:45 và tự tắt từ
  09:30 khi không còn lượt nào chạy, `deploy/vm/README_vm.md` §10). Chỉ có lịch khi `RETAIL_BACKUP_SCHEDULE_ENABLED=true`.
  Chỉ máy chạy production (VM) đặt biến này: hai máy cùng đẩy sẽ ghi đè cùng tên file.
- Logic ở `scripts/ops/sao_luu.py`. DAG gọi hai lệnh: `tao` rồi `day`.
- Nội dung của `sao_luu_<yyyymmdd>.tar.gz`:
  - `neon_tai_khoan.dump`: `pg_dump --format=custom --schema app_auth` của DB tài khoản;
  - `airflow_metadata.dump`: `pg_dump` DB metadata Airflow;
  - `pipeline/state.json`, `pipeline/history.jsonl` của `warehouse/pipeline/docker`, nếu có. Target databricks giữ sổ release thật
    ở `retail_control.state` và `retail_control.run_history` trên Databricks; hai bảng này có Delta time travel. File local thường
    chỉ phản ánh các lượt DuckDB;
  - sổ hợp đồng: `hop_dong/local/` (`warehouse/ui_nhap/hop_dong_da_duyet`, mount chỉ đọc), `hop_dong/volume/`
    (`<RETAIL_NHAP_VOLUME>/hop_dong_da_duyet`, sổ thật của đường nạp đợt trên cloud) và `hop_dong/nhap/<yêu cầu>/`;
  - `manifest.json`: mã băm SHA-256 từng file, phiên bản `pg_dump` và server, số tài khoản lúc sao lưu, số `dag_run`.
- Ghi vào `backups/` trên VM (thư mục 700, file 600) kèm `….tar.gz.sha256`. Đẩy lên Volume
  `/Volumes/<catalog>/pipeline_landing/backups/`: lần đầu DAG tự tạo Volume; tải lại để so SHA-256, lệch thì task lỗi.
- Giữ 14 bản gần nhất ở mỗi nơi. Chỉ xóa file đúng mẫu `sao_luu_<yyyymmdd>.tar.gz(.sha256)`.
- Mật khẩu không nằm trên dòng lệnh: nó đi qua `PGPASSWORD` của tiến trình con. Lỗi của `pg_dump`/`psql` được che mọi secret
  trước khi in vào log.
- Không `DEEP CLONE` bảng Databricks (quota 500 bảng). Bản dữ liệu đã có snapshot bất biến trên Volume, release có phiên bản,
  Delta time travel và lệnh `rollback`.
- `pg_dump` lấy từ postgresql-client có sẵn trong image Airflow (bản 18, `deploy/airflow/Dockerfile`). Phải cùng hoặc mới hơn bản
  server: Neon và `postgres:17` của metadata.

### 5.3. Khôi phục thử

```
sudo -iu retail
cd ~/retail-analytics
bash deploy/vm/khoi_phuc_thu.sh                       # bản mới nhất
bash deploy/vm/khoi_phuc_thu.sh sao_luu_20261218.tar.gz
```

Script làm các bước sau:

1. Dựng một container `postgres:18` tạm, không có mạng.
2. Kiểm SHA-256.
3. `pg_restore --no-owner --no-privileges` cả hai dump vào hai DB tạm.
4. Đếm `app_auth.users` và so với số trong `manifest.json`.
5. Xóa container tạm.

Kết quả: thoát 0 là đạt, 1 là lệch hoặc lỗi. Thoát 3 nghĩa là lúc sao lưu có tài khoản mới giữa chừng nên manifest không ghi số;
khi đó so tay với trang quản trị. Script không đụng Neon hay Postgres metadata đang chạy.

**Khôi phục thật** (mất DB tài khoản) làm thủ công, có Claude rà. Tạo DB/branch mới trên Neon rồi chạy:

```
pg_restore --no-owner --no-privileges -d <URL owner mới> neon_tai_khoan.dump
```

Sau đó trỏ `[app_db] url` của Streamlit sang DB mới và Reboot app.
