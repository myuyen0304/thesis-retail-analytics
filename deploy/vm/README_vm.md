# Airflow production trên AWS EC2 (phiếu d2, P3)

Viết 2026-12-17; đổi đích sang AWS EC2 cùng ngày, vì tài khoản Azure for Students bị từ chối. Airflow chạy trên **một máy EC2**
bằng Docker Compose, thay cho Airflow trong Docker trên laptop của PM. Databricks vẫn là kho dữ liệu duy nhất. Máy chỉ điều phối
(Airflow + metadata Postgres) và giữ bản sao lưu.

**Vận hành cách 2 (PM chốt):** máy chỉ bật quanh lịch 08:00, không chạy 24/7.

| Giờ (Asia/Ho_Chi_Minh) | Việc | Ai làm |
|---|---|---|
| 07:45 | Bật máy (`StartInstances`) | EventBridge Scheduler |
| ~07:47 | Docker lên, container `restart: unless-stopped` tự lên | systemd trên máy |
| 08:00 | `retail_batch_pipeline` | Airflow |
| 09:15 | `sao_luu_hang_ngay` | Airflow |
| 09:30, 09:40, … | Tắt máy nếu đủ điều kiện (`deploy/vm/tat_khi_xong.sh`) | systemd timer trên máy |
| 13:00 | Tắt cứng (`StopInstances`), chốt an toàn | EventBridge Scheduler |

Máy chỉ tự tắt khi đủ bốn điều kiện:

- không có `dag_run` nào đang chạy hoặc chờ;
- lượt 08:00 hôm nay đã kết thúc (success hoặc failed);
- không có file cờ `/home/retail/giu_may_bat`;
- máy đã bật ít nhất 20 phút.

Không bao giờ tắt giữa lượt build, trừ chốt 13:00.

Nếu máy bật trễ hơn 08:00 (khởi động chậm), Airflow vẫn tạo lượt 08:00 của ngày đó ngay khi scheduler lên. Với `catchup=False`,
`CronTriggerTimetable` chọn mốc cron gần nhất đã qua.

| Thông số | Giá trị |
|---|---|
| Vùng | `us-east-1` (N. Virginia) |
| AMI | Ubuntu Server 24.04 LTS, 64-bit (x86) |
| Loại máy | `m7i-flex.large` (2 vCPU, 8 GiB); dự phòng `t3.large` |
| Ổ | gp3 40 GiB |
| Đăng nhập | key pair `.pem`, user `ubuntu` của AMI. Các script không phụ thuộc tên này: chỉ cần chạy bằng `sudo` |
| Mạng | Security Group chỉ mở 22 cho "My IP". **Không** dùng Elastic IP: IP public đổi mỗi lần bật (cách lấy IP: §1.7). Giao diện Airflow vào qua đường hầm SSH |

Script đi kèm, cùng thư mục:

- `cai_dat.sh`: cài Docker, tạo user `retail`, bật ufw, đặt code, kiểm `code_version`, dựng image, bật Airflow, cài timer tự tắt.
- `code_version.py`: tính `code_version()` bằng python3 trần.
- `tat_khi_xong.sh`, `retail-tat-khi-xong.service`, `retail-tat-khi-xong.timer`: tự tắt máy. Logic quyết định nằm ở
  `scripts/ops/quyet_dinh_tat.py`, có test.
- `khoi_phuc_thu.sh`: khôi phục thử bản sao lưu vào một Postgres tạm.

Secret: `docs/quan_ly_secret.md`.

> Không cài gì lên máy Windows của PM: không cài AWS CLI. Phía Windows chỉ dùng `git`, `ssh`/`scp` và `tar` có sẵn
> (OpenSSH và `tar.exe` đi kèm Windows 10/11). Lệnh `aws` nếu cần thì chạy trong **AWS CloudShell** (biểu tượng `>_` trên thanh
> trên cùng của Console, đã có sẵn AWS CLI và quyền của IAM user đang đăng nhập).

Trong các lệnh dưới, `$Pem` là đường dẫn file `.pem` và `<IP>` là IP public hiện tại của máy (§1.7).

## Mục lục

1. Tạo máy EC2 trên AWS Console
2. Chuẩn bị gói code trên máy PM (cách A)
3. Chạy `cai_dat.sh` lần 1
4. Điền `.env.airflow.local` trên máy
5. Đưa dữ liệu lên máy
6. **Bước bắt buộc: tắt lịch Airflow trên máy PM**
7. Chạy `cai_dat.sh` lần 2: dựng image, bật Airflow
8. Mở giao diện Airflow qua SSH
9. Lượt đầu trên máy: kiểm bỏ qua rồi mới trigger
10. Bật lịch 08:00, sao lưu 09:15, bật/tắt máy tự động
11. Sao lưu: chạy thử và khôi phục thử
12. Nghiệm thu P3
13. Vận hành hằng ngày, chi phí, quay về máy PM
14. Bằng chứng cho báo cáo

---

## 1. Tạo máy EC2 trên AWS Console

PM đăng nhập Console bằng **IAM user**. Chọn vùng **US East (N. Virginia) us-east-1** ở góc phải trên trước khi làm.

### 1.1. Quyền IAM tối thiểu của IAM user

Nếu IAM user đã có `AdministratorAccess` thì bỏ qua mục này. Nếu chưa, người quản trị tài khoản (root hoặc admin) gắn
inline policy dưới cho IAM user của PM: IAM → Users → chọn user → Add permissions → Create inline policy → JSON.
Thay `<ACCOUNT_ID>` bằng mã tài khoản 12 số (góc phải trên của Console).

Policy này **chưa thử trên tài khoản thật**. Console báo thiếu action nào thì thêm đúng action đó, đừng mở rộng thành `*`.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Sid": "Ec2TrongNVirginia", "Effect": "Allow",
     "Action": ["ec2:Describe*", "ec2:RunInstances", "ec2:CreateTags", "ec2:StartInstances", "ec2:StopInstances",
                "ec2:TerminateInstances", "ec2:ModifyInstanceAttribute", "ec2:GetConsoleOutput",
                "ec2:CreateKeyPair", "ec2:ImportKeyPair", "ec2:DeleteKeyPair",
                "ec2:CreateSecurityGroup", "ec2:AuthorizeSecurityGroupIngress", "ec2:RevokeSecurityGroupIngress",
                "ec2:ModifySecurityGroupRules", "ec2:DeleteSecurityGroup"],
     "Resource": "*", "Condition": {"StringEquals": {"aws:RequestedRegion": "us-east-1"}}},
    {"Sid": "RoleChoScheduler", "Effect": "Allow",
     "Action": ["iam:CreateRole", "iam:GetRole", "iam:PutRolePolicy", "iam:GetRolePolicy", "iam:DeleteRolePolicy",
                "iam:DeleteRole", "iam:ListRolePolicies", "iam:ListAttachedRolePolicies"],
     "Resource": "arn:aws:iam::<ACCOUNT_ID>:role/retail-scheduler-ec2"},
    {"Sid": "TraoRoleChoScheduler", "Effect": "Allow", "Action": "iam:PassRole",
     "Resource": "arn:aws:iam::<ACCOUNT_ID>:role/retail-scheduler-ec2",
     "Condition": {"StringEquals": {"iam:PassedToService": "scheduler.amazonaws.com"}}},
    {"Sid": "LietKeRole", "Effect": "Allow", "Action": "iam:ListRoles", "Resource": "*"},
    {"Sid": "EventBridgeScheduler", "Effect": "Allow",
     "Action": ["scheduler:CreateSchedule", "scheduler:UpdateSchedule", "scheduler:GetSchedule",
                "scheduler:ListSchedules", "scheduler:DeleteSchedule", "scheduler:ListScheduleGroups"],
     "Resource": "*"},
    {"Sid": "Budgets", "Effect": "Allow", "Action": ["budgets:ViewBudget", "budgets:ModifyBudget"], "Resource": "*"},
    {"Sid": "CloudShell", "Effect": "Allow", "Action": "cloudshell:*", "Resource": "*"}
  ]
}
```

IAM user chỉ xem và đặt Budgets được khi root đã bật **Account → IAM user and role access to Billing information → Activate**.

### 1.2. Key pair

EC2 → **Key pairs** → **Create key pair**:

- Name: `retail-airflow`;
- Type: ED25519 (hoặc RSA);
- Format: **.pem**.

Trình duyệt tải file `.pem` về; lưu vào `C:\Users\<PM>\.ssh\retail-airflow.pem`. OpenSSH của Windows chỉ chịu dùng khóa khi
chỉ riêng user của PM đọc được file. Chạy PowerShell:

```powershell
$Pem = "$HOME\.ssh\retail-airflow.pem"
icacls $Pem /inheritance:r /grant:r "$($env:USERNAME):(R)"
```

### 1.3. Tạo máy

EC2 → **Instances** → **Launch instances**:

| Ô | Chọn |
|---|---|
| Name | `retail-airflow` |
| Application and OS Images | **Ubuntu** → **Ubuntu Server 24.04 LTS (HVM), SSD Volume Type**, Architecture **64-bit (x86)** |
| Instance type | **m7i-flex.large**. Không có trong danh sách hoặc bị từ chối thì dùng **t3.large** |
| Key pair | `retail-airflow` |
| Network settings → Edit | VPC mặc định; **Auto-assign public IP: Enable**; Create security group tên `retail-airflow-ssh`; chỉ một rule: Type **SSH**, Port 22, Source type **My IP** |
| Configure storage | **40 GiB gp3**; giữ *Delete on termination*; mã hóa để mặc định |
| Advanced details → Shutdown behavior | **Stop** |
| Advanced details → Termination protection | **Enable** |
| Advanced details → Stop protection | **Disable** (bật thì lịch EventBridge không dừng được máy) |

Bấm **Launch instance**. Chép **Instance ID** (`i-…`) để dùng ở §10.

**Không** cấp Elastic IP. Máy chỉ bật khoảng 2 giờ mỗi ngày, IP đổi mỗi lần bật là chấp nhận được.

### 1.4. Budgets

Billing and Cost Management → **Budgets** → **Create budget**:

- Use a template: **Monthly cost budget**;
- Budget name: `retail-airflow`;
- Budgeted amount: `25`;
- Email: email của PM.

Sau khi tạo, mở budget → **Edit alerts**, để hai ngưỡng **Actual cost** theo **Absolute value**:

- ngưỡng 1: **10 USD**;
- ngưỡng 2: **25 USD**.

Budget chỉ gửi email, không tự tắt máy.

**Chi phí: ước lượng, xem trang giá EC2 (On-Demand, N. Virginia) và trang Free Tier của tài khoản.** Tính tiền gồm:

- giờ chạy máy;
- ổ gp3 40 GiB, tính cả khi máy dừng;
- IPv4 public, tính theo giờ khi máy chạy.

Với cách 2 (khoảng 2 giờ/ngày), phần lớn chi phí là ổ đĩa. Chạy 24/7 thì đắt hơn nhiều lần.

### 1.5. Giới hạn SSH theo IP

Security Group `retail-airflow-ssh` chỉ có rule cổng 22, source là IP của PM. IP nhà đổi thì SSH bị chặn:
EC2 → Security Groups → `retail-airflow-ssh` → Edit inbound rules → Source **My IP** → Save. Không mở 8080 hay cổng nào khác.

### 1.6. Quyền khi quản trị bằng CloudShell (tùy chọn)

Mọi việc trong README làm được bằng Console. CloudShell chỉ dùng để đọc nhanh, ví dụ lấy IP (§1.7) hay xem lịch (§10).

### 1.7. Lấy IP mới mỗi lần máy bật

- Console: EC2 → Instances → `retail-airflow` → **Public IPv4 address**.
- CloudShell:

  ```bash
  aws ec2 describe-instances --region us-east-1 --filters Name=tag:Name,Values=retail-airflow \
    --query 'Reservations[].Instances[].[InstanceId,State.Name,PublicIpAddress]' --output text
  ```

Thử SSH (PowerShell):

```powershell
ssh -i $Pem ubuntu@<IP>
```

Lần đầu gặp IP mới, ssh hỏi xác nhận fingerprint của máy. IP cũ có thể đã thuộc máy khác của AWS, nên đừng tắt kiểm này.

## 2. Chuẩn bị gói code trên máy PM (cách A)

Bản đang active trên Databricks có `code_version` **`d87e8add…`**, đúng là code của commit **`213e8fb`**. Code ở `main`
cho mã khác, nên chạy `main` thì lượt đầu sẽ dựng release mới khoảng 183 bảng (quota 500). Vì vậy:

- mọi file **bị băm** lấy từ `213e8fb`;
- chỉ các file của P1–P3 lấy từ nhánh P1–P3. Không file nào trong số này bị băm.

Không lấy cả thư mục `deploy/` của nhánh: `retail_dot_pipeline.py` ở `main` truyền tham số mà `cli.py` của `213e8fb` chưa có.

PowerShell trên máy PM. Claude chính điền `$Nhanh` khi commit nhánh P1–P3.

```powershell
$Src = 'D:\retail-analytics'
$Nhanh = '<nhanh-p1-p3>'      # ví dụ origin/ops/airflow-vm
git -C $Src fetch origin
git -C $Src -c core.autocrlf=false archive --format=tar -o $env:TEMP\code_213e8fb.tar 213e8fbd193653b1c39475f8c29ad12371fe6fea
git -C $Src -c core.autocrlf=false archive --format=tar -o $env:TEMP\vm_p1p3.tar $Nhanh `
  docker-compose.airflow.yml .env.airflow.example .dockerignore `
  deploy/airflow/Dockerfile deploy/airflow/dags/sao_luu_hang_ngay.py `
  deploy/vm/README_vm.md deploy/vm/cai_dat.sh deploy/vm/code_version.py deploy/vm/khoi_phuc_thu.sh `
  deploy/vm/tat_khi_xong.sh deploy/vm/retail-tat-khi-xong.service deploy/vm/retail-tat-khi-xong.timer `
  scripts/ops/kiem_secret.py scripts/ops/sao_luu.py scripts/ops/quyet_dinh_tat.py docs/quan_ly_secret.md
scp -i $Pem $env:TEMP\code_213e8fb.tar $env:TEMP\vm_p1p3.tar ubuntu@<IP>:/tmp/
```

`core.autocrlf=false` giữ đúng byte trong repo (LF), để `code_version` trên VM khớp và script `.sh` chạy được.

## 3. Chạy `cai_dat.sh` lần 1

Trên máy EC2 (`ssh -i $Pem ubuntu@<IP>`):

```bash
mkdir -p /tmp/p1p3 && tar -xf /tmp/vm_p1p3.tar -C /tmp/p1p3
sudo bash /tmp/p1p3/deploy/vm/cai_dat.sh --code /tmp/code_213e8fb.tar --phu /tmp/vm_p1p3.tar
```

Lần 1 làm các việc sau:

- cài Docker Engine và compose plugin (apt repo chính thức của Docker);
- tạo user `retail` trong nhóm `docker`, thêm lệnh tắt `dc`;
- bật ufw, chỉ cho SSH;
- giải nén code vào `/home/retail/retail-analytics`;
- **in `code_version` và so với `d87e8add…`; lệch thì dừng**;
- tạo `.env.airflow.local` quyền 600 từ mẫu rồi dừng, chưa dựng image.

Trong lúc cài, máy không tự tắt. Timer chỉ được cài ở lần 2, và lần nào `cai_dat.sh` cũng tạo file cờ `/home/retail/giu_may_bat`.
File cờ giữ máy bật suốt §7–§12. Đừng xóa sớm: unpause `retail_batch_pipeline` vào buổi chiều thì Airflow tạo ngay lượt 08:00
của hôm đó, và lượt đó xong là máy đủ điều kiện tắt. Xóa file cờ ở dòng cuối của §12.

## 4. Điền `.env.airflow.local` trên VM

Không dán secret vào chat. PM mở file `.env.airflow.local` trên máy mình để chép giá trị.

```bash
sudo -iu retail
cd ~/retail-analytics
nano .env.airflow.local
```

Cách điền:

- **Bốn secret Airflow:** sinh mới trên VM, mỗi biến một lần `openssl rand -hex 32`. Các biến là
  `RETAIL_AIRFLOW_ADMIN_PASSWORD`, `AIRFLOW_JWT_SECRET`, `AIRFLOW_DB_PASSWORD`, và `RETAIL_AIRFLOW_ADMIN_USER`
  (tên user tự đặt, không dùng `admin`). Ghi mật khẩu đăng nhập Airflow vào trình quản lý mật khẩu của PM.
- **Lịch:** `RETAIL_PIPELINE_SCHEDULE_ENABLED=false` và `RETAIL_BACKUP_SCHEDULE_ENABLED=false`. Bật ở bước 10.
- **Target và phần mở rộng:**
  - `RETAIL_PIPELINE_DEFAULT_TARGET=databricks`;
  - `RETAIL_PIPELINE_DEFAULT_EXTENSIONS` **giống hệt** máy PM, ví dụ `orders_enriched`. Lệch thì `snapshot_id` khác, lượt đầu không bỏ qua.
- **Databricks:** chép từ `.env.airflow.local` của máy PM.
  - `DATABRICKS_HOST`, `DATABRICKS_WAREHOUSE_ID`, `RETAIL_DATABRICKS_CATALOG`;
  - ba cặp `*_CLIENT_ID`/`*_CLIENT_SECRET`;
  - `RETAIL_NHAP_VOLUME`.
- **Sao lưu:** `RETAIL_AUTH_BACKUP_DSN` theo `docs/quan_ly_secret.md` §5: user chỉ đọc trên Neon, endpoint **không có** `-pooler`.
  Bỏ dòng `RETAIL_BACKUP_VOLUME` nếu dùng thư mục mặc định `/Volumes/<catalog>/pipeline_landing/backups`.
- Dòng nào không dùng thì **xóa hẳn**. `cai_dat.sh` chặn dòng để trống.

Muốn chép nguyên file từ máy PM thay vì gõ tay (PowerShell, đi qua SSH nên được mã hóa):

```powershell
scp -i $Pem D:\retail-analytics\.env.airflow.local ubuntu@<IP>:/tmp/env_tam
```

Rồi trên VM:

```bash
sudo install -m 600 -o retail -g retail /tmp/env_tam /home/retail/retail-analytics/.env.airflow.local && shred -u /tmp/env_tam
```

Sau đó vẫn phải sửa theo các ý trên: thêm bốn secret mới, đặt hai cờ lịch `false`, thêm `RETAIL_AUTH_BACKUP_DSN`.

## 5. Đưa dữ liệu lên VM

Lượt đầu chỉ bỏ qua khi `data/` trên VM **giống từng byte** với máy PM: `snapshot_id` là mã băm nội dung.
Vì vậy chép thẳng từ máy PM, không tải lại.

**5.1. Lấy snapshot đang active** (PowerShell trên máy PM, lúc Airflow của PM còn chạy; lệnh chỉ đọc):

```powershell
docker exec -w /opt/retail retail-analytics-airflow-scheduler-1 /opt/pipeline/bin/python -c "from scripts.pipeline.runtime import Databricks; from scripts.pipeline.state import Registry; c = Databricks(); p = Registry('warehouse/pipeline/docker', c.query).read()['payload']; c.close(); a = p['active']; r = p['releases'][a]; print('active', a, 'snapshot', r['snapshot_id'], 'code', r['code_version'][:8])"
```

Ghi lại `snapshot` (12 ký tự hex). `code` phải là `d87e8add`.

**5.2. Đóng gói và chép** (PowerShell, `tar.exe` có sẵn trong Windows). Thay `<SNAPSHOT>` bằng mã ở 5.1.

- Thư mục `nhap\` chỉ cần nếu còn yêu cầu nạp đợt dở dang; không có thì bỏ khỏi lệnh thứ hai.
- `data_demo\` chỉ cần cho DAG nạp đợt demo; không có thì bỏ.
- Không chép `runs\` (khoảng 933 MB, không cần).

```powershell
cd D:\retail-analytics
dir warehouse\pipeline\docker          # xem mục nào thật sự có
tar -czf $env:TEMP\data.tgz data
# Chỉ ghi vào lệnh dưới những mục có trong kết quả dir. Target databricks giữ sổ release ở retail_control trên cloud,
# nên state.json / history.jsonl / nhap có thể không có; tar.exe báo lỗi nếu nêu tên mục không tồn tại.
tar -czf $env:TEMP\pipeline_docker.tgz -C warehouse/pipeline docker/snapshots/<SNAPSHOT> docker/state.json docker/history.jsonl docker/nhap
scp -i $Pem $env:TEMP\data.tgz $env:TEMP\pipeline_docker.tgz ubuntu@<IP>:/tmp/
```

Không có mục nào ngoài `snapshots/<SNAPSHOT>` cũng được: `prepare` tự dựng lại snapshot từ `data/` và cho cùng `snapshot_id`.

`data/` khoảng 391 MB, nén còn ít hơn. Mạng 20 Mbit/s mất khoảng 3–5 phút.

**5.3. Giải nén trên VM:**

```bash
cd /home/retail/retail-analytics
sudo tar -xzf /tmp/data.tgz -C .
sudo tar -xzf /tmp/pipeline_docker.tgz -C warehouse/pipeline
sudo chown -R retail:retail data && sudo chown -R 50000:0 warehouse/pipeline data/ui_nhap_cloud
sudo rm /tmp/data.tgz /tmp/pipeline_docker.tgz
```

**Phương án dự phòng: tải lại từ link Google Drive** ghi trong `README.md` ở gốc repo. Phải cài thêm công cụ trên VM (ví dụ `gdown`).
Bản Drive có thể khác bản trên máy PM, ví dụ thiếu file mở rộng `orders_enriched`. Khi đó `snapshot_id` lệch và lượt đầu
**không** bỏ qua; đến bước 9 phải dừng. Chỉ dùng khi không chép được từ máy PM.

## 6. BƯỚC BẮT BUỘC: tắt lịch Airflow trên máy PM

`writer_lock` chỉ chặn hai writer trên **cùng một máy**. Máy PM và VM cùng bật lịch thì hai lượt 08:00 cùng ghi sổ release và cùng đẩy
bản sao lưu cùng tên. Làm hết bước này **trước** khi bật bất kỳ DAG nào trên VM.

PowerShell trên máy PM:

```powershell
# 1) Dừng hai DAG có lịch
docker exec retail-analytics-airflow-scheduler-1 airflow dags pause -y retail_batch_pipeline
docker exec retail-analytics-airflow-scheduler-1 airflow dags pause -y nhap_du_lieu_do
docker exec retail-analytics-airflow-scheduler-1 airflow dags list   # cả hai phải is_paused = True
# 2) Đổi cờ lịch trong D:\retail-analytics\.env.airflow.local
#    RETAIL_PIPELINE_SCHEDULE_ENABLED=false
# 3) Dừng hẳn Airflow của máy PM (container dừng tay thì không tự lên lại khi Docker khởi động)
docker stop retail-analytics-airflow-scheduler-1 retail-analytics-airflow-dag-processor-1 retail-analytics-airflow-api-1
docker ps --format "{{.Names}}" | Select-String airflow           # không còn dòng nào của project retail-analytics
```

Xong bước này PM mới được dùng `--da-tat-lich-may-pm` ở bước 10.

## 7. Chạy `cai_dat.sh` lần 2: dựng image, bật Airflow

```bash
sudo bash /home/retail/retail-analytics/deploy/vm/cai_dat.sh
```

(Từ lần 2 gọi script trong thư mục code; `/tmp` có thể bị xóa khi VM khởi động lại.)

Lần này script làm các việc sau:

- kiểm `.env.airflow.local` mà không in giá trị: quyền 600, không dòng trống, đủ biến, secret đủ dài;
- kiểm `data/`;
- `docker compose build`;
- **in `code_version` bên trong image và so lại**;
- kiểm `pg_dump` có trong image;
- `up -d` ba dịch vụ;
- cài và bật timer `retail-tat-khi-xong` (§10).

Dựng image lần đầu mất khoảng 10–20 phút. Bước pip tải thư viện trên VM, không trên máy PM.

## 8. Mở giao diện Airflow qua SSH

PowerShell trên máy PM. Giữ cửa sổ mở trong lúc dùng.

```powershell
ssh -i $Pem -L 8080:127.0.0.1:8080 ubuntu@<IP>
```

Mở http://127.0.0.1:8080 và đăng nhập bằng `RETAIL_AIRFLOW_ADMIN_USER`/`RETAIL_AIRFLOW_ADMIN_PASSWORD` của VM.
Cổng 8080 trên máy PM bận thì dùng `-L 18080:127.0.0.1:8080` và mở http://127.0.0.1:18080.

## 9. Lượt đầu trên VM: kiểm bỏ qua rồi mới trigger

Trigger DAG thì `prepare → forecast → build` chạy liền nhau, không dừng giữa chừng được. Vì vậy chạy riêng `prepare` bằng CLI trước.
Thay `--extension` bằng đúng danh sách trong `RETAIL_PIPELINE_DEFAULT_EXTENSIONS`; không có phần mở rộng thì bỏ tham số này.

```bash
sudo -iu retail
cd ~/retail-analytics
dc exec airflow-scheduler /opt/pipeline/bin/python -m scripts.pipeline.cli prepare \
  --run-id vm-thu-01 --target databricks --root warehouse/pipeline/docker --extension orders_enriched
dc exec airflow-scheduler grep '"stage"' warehouse/pipeline/docker/runs/vm-thu-01/context.json
```

- Ra `"stage": "skipped"`: `snapshot_id` và `code_version` trùng bản active. Đi tiếp.
- Ra `"stage": "prepared"`: **DỪNG**, không chạy `forecast`/`build`, không trigger DAG. Báo Claude.
  Chạy tiếp sẽ dựng thêm khoảng 183 bảng khi chưa kiểm quota (TC54).

Đạt thì trong giao diện Airflow:

1. Unpause `retail_batch_pipeline`. Lịch vẫn tắt vì cờ đang `false`.
2. **Trigger** không đổi tham số.
3. Mọi task xanh, log ghi bỏ qua.

Kiểm lịch sử:

```bash
dc exec airflow-scheduler /opt/pipeline/bin/python -m scripts.pipeline.cli history --target databricks --root warehouse/pipeline/docker --limit 6
```

## 10. Bật lịch 08:00, sao lưu 09:15, bật/tắt máy tự động

Chỉ làm sau khi xong bước 6 và bước 9 đạt.

### 10.1. Bật lịch trong Airflow

```bash
sudo -iu retail
cd ~/retail-analytics
nano .env.airflow.local     # RETAIL_PIPELINE_SCHEDULE_ENABLED=true, RETAIL_BACKUP_SCHEDULE_ENABLED=true
exit
sudo bash /home/retail/retail-analytics/deploy/vm/cai_dat.sh --da-tat-lich-may-pm
```

Script dựng lại image (dùng cache, nhanh) và tạo lại container để nhận biến mới.

Trong giao diện:

- unpause `retail_batch_pipeline` và `sao_luu_hang_ngay`, cả `nhap_du_lieu_do` nếu dùng nạp đợt trên cloud;
- kiểm `retail_batch_pipeline` có *Next run* 08:00 và `sao_luu_hang_ngay` có *Next run* 09:15 (Asia/Ho_Chi_Minh).

### 10.2. Role IAM cho EventBridge Scheduler

Role này chỉ được Start/Stop đúng máy `retail-airflow`.

1. IAM → **Roles** → **Create role** → Trusted entity type **Custom trust policy**, dán (thay `<ACCOUNT_ID>`):

   ```json
   {"Version": "2012-10-17",
    "Statement": [{"Effect": "Allow", "Principal": {"Service": "scheduler.amazonaws.com"}, "Action": "sts:AssumeRole",
                   "Condition": {"StringEquals": {"aws:SourceAccount": "<ACCOUNT_ID>"}}}]}
   ```

2. Next, bỏ qua bước gắn policy có sẵn. Role name `retail-scheduler-ec2` → Create role.
3. Mở role → **Add permissions** → **Create inline policy** → JSON (thay `<ACCOUNT_ID>`, `<INSTANCE_ID>`):

   ```json
   {"Version": "2012-10-17",
    "Statement": [{"Effect": "Allow", "Action": ["ec2:StartInstances", "ec2:StopInstances"],
                   "Resource": "arn:aws:ec2:us-east-1:<ACCOUNT_ID>:instance/<INSTANCE_ID>"}]}
   ```

   Policy name `retail-start-stop-mot-may`.

Nếu ổ được mã hóa bằng khóa KMS do tài khoản tự tạo (customer managed key), thêm `kms:CreateGrant` trên khóa đó. Không có quyền
này thì máy bật lên rồi tự dừng ngay. Mã hóa mặc định (`aws/ebs`) hoặc không mã hóa thì không cần.

### 10.3. Hai lịch EventBridge

Amazon EventBridge → **Scheduler** → **Schedules** → **Create schedule**. Tạo hai lịch giống nhau trừ tên, giờ và API:

| Ô | Lịch bật | Lịch tắt cứng |
|---|---|---|
| Schedule name | `retail-ec2-bat-0745` | `retail-ec2-tat-1300` |
| Occurrence | Recurring schedule | Recurring schedule |
| Time zone | **Asia/Ho_Chi_Minh** | **Asia/Ho_Chi_Minh** |
| Schedule type | Cron-based | Cron-based |
| Cron expression | `45 7 * * ? *` | `0 13 * * ? *` |
| Flexible time window | **Off** | **Off** |
| Target | All APIs → **Amazon EC2** → **StartInstances** | All APIs → **Amazon EC2** → **StopInstances** |
| Input | `{"InstanceIds": ["<INSTANCE_ID>"]}` | `{"InstanceIds": ["<INSTANCE_ID>"]}` |
| Action after schedule completion | NONE | NONE |
| Permissions | **Use existing role** → `retail-scheduler-ec2` | **Use existing role** → `retail-scheduler-ec2` |

Kiểm trong CloudShell:

```bash
aws scheduler get-schedule --region us-east-1 --name retail-ec2-bat-0745 \
  --query '[State,ScheduleExpression,ScheduleExpressionTimezone,Target.Arn]'
```

Lịch 13:00 là chốt an toàn: nó tắt cả khi PM đang demo. Hôm nào cần máy sau 13:00 thì tạm **Disable** lịch `retail-ec2-tat-1300`
và nhớ **Enable** lại.

### 10.4. Tự tắt khi lượt đã xong (trên máy)

`cai_dat.sh` lần 2 đã cài `retail-tat-khi-xong.timer`. Timer chạy mỗi 10 phút từ 09:30 tới 23:50 giờ Việt Nam và gọi
`tat_khi_xong.sh`. Script này hỏi Airflow trong container (`airflow dags list`, `airflow dags list-runs`) rồi để
`scripts/ops/quyet_dinh_tat.py` quyết định. Máy chỉ `shutdown -h now` (Shutdown behavior = Stop) khi đủ bốn điều kiện:

- (a) không `dag_run` nào ở trạng thái running/queued;
- (b) lượt theo lịch của `retail_batch_pipeline` hôm nay đã success/failed;
- (c) không có `/home/retail/giu_may_bat`;
- (d) máy đã bật ít nhất 20 phút.

Không hỏi được Airflow thì giữ máy; lịch 13:00 lo phần còn lại.

```bash
systemctl list-timers retail-tat-khi-xong.timer      # lần chạy kế tiếp
journalctl -u retail-tat-khi-xong -n 20 --no-pager    # các quyết định đã đưa ra
sudo bash /home/retail/retail-analytics/deploy/vm/tat_khi_xong.sh --thu   # chỉ in quyết định, không tắt
```

**Giữ máy bật khi demo hoặc sửa:**

- Bật máy tay: EC2 → Instances → Start instance.
- Ngay sau khi SSH vào:

  ```bash
  sudo -u retail touch /home/retail/giu_may_bat
  ```

  Nếu quên, máy có thể tự tắt sau 20 phút, khi lượt 08:00 hôm đó đã xong.
- Xong việc: `sudo rm /home/retail/giu_may_bat`. Máy tắt ở lần kiểm kế tiếp, hoặc lúc 13:00.

## 11. Sao lưu: chạy thử và khôi phục thử

1. Trong giao diện, trigger tay `sao_luu_hang_ngay` (`day_len_volume = true`). Hai task xanh.
   Lần đầu DAG tạo Volume `pipeline_landing.backups` bằng service principal của pipeline.
2. File trên VM:

   ```bash
   sudo ls -l /home/retail/retail-analytics/backups
   ```

   Phải có `sao_luu_<yyyymmdd>.tar.gz` và `.sha256`.
3. File trên Volume: Databricks → **Catalog** → `<catalog>` → `pipeline_landing` → `backups`.
4. Khôi phục thử. So số in ra với số tài khoản trên trang quản trị của app.

   ```bash
   sudo -iu retail
   cd ~/retail-analytics
   bash deploy/vm/khoi_phuc_thu.sh
   ```

   Lần đầu Docker tải image `postgres:18` về VM.
5. Mật khẩu không có trong log task. Lệnh in `SẠCH` hoặc tên file có chứa mật khẩu:

   ```bash
   dc exec -T airflow-scheduler /opt/pipeline/bin/python -c "import os, pathlib, urllib.parse as u; pw = [u.urlsplit(os.environ[k]).password for k in ('RETAIL_AUTH_BACKUP_DSN', 'RETAIL_AIRFLOW_DB_BACKUP_DSN')]; hits = [str(p) for p in pathlib.Path('/opt/airflow/logs').rglob('*') if p.is_file() and p.name != 'passwords.json' and any(x and x in p.read_text(errors='ignore') for x in pw)]; print('SẠCH' if not hits else hits)"
   ```

## 12. Nghiệm thu P3

| Mục | Cách kiểm |
|---|---|
| Một lượt theo lịch trên VM có trong `retail_control.run_history`, kết quả `bo_qua` hoặc `dat` | Sáng hôm sau, lệnh `history` ở bước 9 |
| App public vẫn đọc đúng bản active | Mở app public, xem mã bản và giờ công bố như trước khi chuyển |
| Lượt hỏng không đổi bản active (TC42/TC45 trên VM) | Xem dưới bảng |
| Reboot, Airflow tự lên | `sudo reboot`, chờ 2–3 phút, `docker ps` thấy `airflow-api`, `airflow-scheduler`, `airflow-dag-processor`, `airflow-db` đều Up |
| **Stop/Start máy → Airflow tự lên, lịch 08:00 chạy** | File cờ đang có (từ `cai_dat.sh`). Stop máy trên Console, Start lại, lấy IP mới, SSH, `docker ps` thấy bốn container Up mà không gõ `up`. Sáng hôm sau, sau khi đã xóa file cờ (bước cuối dưới đây): máy tự bật 07:45 (EC2 → Instances → State), lượt 08:00 có trong `history`, sao lưu 09:15 có file mới, máy tự tắt (`journalctl -u retail-tat-khi-xong` có dòng `TẮT`, State = stopped) |
| Không tắt giữa lượt | Trong `journalctl -u retail-tat-khi-xong` của ngày đầu: các lần kiểm trước khi lượt 08:00 xong đều ghi `GIỮ MÁY` |

Cách thử lượt hỏng:

1. Trong `.env.airflow.local`, đặt `DATABRICKS_WAREHOUSE_ID` sai.
2. `dc up -d airflow-api airflow-scheduler airflow-dag-processor`.
3. Trigger tay `retail_batch_pipeline` một lần.
4. Thấy lỗi.
5. Trả lại giá trị đúng và chạy lại lệnh ở bước 2.
6. Kiểm bản active không đổi: lệnh ở 5.1, chạy trong container của VM bằng `dc exec airflow-scheduler`.

**Bước cuối: bật lại chế độ tự tắt.** Xong mọi mục trên (trừ các mục "sáng hôm sau") thì xóa file cờ:

```bash
sudo rm /home/retail/giu_may_bat
sudo bash /home/retail/retail-analytics/deploy/vm/tat_khi_xong.sh --thu   # xem máy sẽ tắt hay giữ, không tắt thật
```

Nếu lượt 08:00 hôm nay đã xong, máy có thể tắt ở lần kiểm kế tiếp (tối đa 10 phút). Sáng hôm sau EventBridge bật lại lúc 07:45.

## 13. Vận hành hằng ngày, chi phí, quay về máy PM

- **Lệnh compose:** luôn dùng `sudo -iu retail` → `cd ~/retail-analytics` → `dc <lệnh>`. `dc` đã kèm `--env-file`.
  Ví dụ: `dc ps`, `dc logs --tail 100 airflow-scheduler`, `dc restart airflow-scheduler`.
- **Mỗi lần vào máy:** lấy IP mới (§1.7). Tạo file cờ giữ máy (§10.4) nếu sẽ làm lâu.
- **Cập nhật hệ điều hành:** `sudo apt-get update && sudo apt-get upgrade -y`, làm sau 09:30 khi đã có file cờ. Cần khởi động lại thì `sudo reboot`.
- **Thay secret:** `docs/quan_ly_secret.md` §4.
- **Đưa code `main` mới lên máy (cách B):** đổi `code_version`, tức là dựng release mới. Phải theo quy trình cửa sổ bảo trì
  (`scripts/ops/cua_so.ps1`): kiểm quota trước, rồi chạy `cai_dat.sh --cap-nhat-code` với `KY_VONG_CODE_VERSION` mới. Chỉ làm khi PM chọn.
- **Đĩa:** bản sao lưu giữ 14 bản. `warehouse/pipeline/docker/runs/` lớn dần theo số lượt chạy; xem bằng
  `sudo du -sh /home/retail/retail-analytics/warehouse`.
- **Chi phí:**
  - Không cần lịch nữa thì Disable cả hai lịch EventBridge và Stop máy. Ổ gp3 vẫn tính tiền khi máy dừng.
  - Không cần máy nữa thì **Terminate**: tắt Termination protection trước, xóa hai lịch, role `retail-scheduler-ec2`, Security Group, key pair.
  - Trước khi Terminate, tải các bản sao lưu cần giữ về máy PM. Thư mục `backups/` cần `sudo` để đọc, nên chép sang `/tmp` trước:

    ```bash
    sudo cp /home/retail/retail-analytics/backups/sao_luu_<yyyymmdd>.tar.gz* /tmp/
    sudo chown ubuntu /tmp/sao_luu_*
    ```

    Rồi trên máy PM: `scp -i $Pem ubuntu@<IP>:/tmp/sao_luu_<yyyymmdd>.tar.gz* .`
- **Quay về Airflow trên máy PM** (máy EC2 hỏng hoặc hết ngân sách):
  1. Trên EC2: tạo file cờ, pause mọi DAG trong giao diện, `dc stop`. Disable lịch `retail-ec2-bat-0745`.
  2. Trên máy PM, sửa `RETAIL_PIPELINE_SCHEDULE_ENABLED=true` trong `D:\retail-analytics\.env.airflow.local`.
  3. Tạo lại container để nhận biến mới. Từ 2026-12-17, compose ở `main` không còn giá trị mặc định cho secret, nên mọi lệnh
     compose phải có `--env-file`. Hàm `Compose` của `scripts/ops/cua_so.ps1` chưa có (chờ PM duyệt sửa), nên gõ trực tiếp
     (PowerShell). `<compose>` là file đã dùng để bật container hiện tại:
     - `D:\retail-analytics\warehouse\cua_so\docker-compose.airflow.yml`: bản sao từ `213e8fb` mà `cua_so.ps1 dung` để lại;
     - hoặc `D:\retail-analytics\docker-compose.airflow.yml` của `main` mới. Bản này cần đủ bốn biến mới trong file env, xem
       `docs/quan_ly_secret.md` §4.3.

     ```powershell
     docker compose -p retail-analytics --project-directory D:\retail-analytics --env-file D:\retail-analytics\.env.airflow.local `
       -f <compose> up -d --no-build airflow-api airflow-scheduler airflow-dag-processor
     ```

  4. Unpause `retail_batch_pipeline` (và `nhap_du_lieu_do` nếu dùng) trên máy PM.

## 14. Bằng chứng cho báo cáo

Lưu ảnh và file vào một thư mục riêng trên máy PM (không commit). Mỗi ảnh để thấy ngày giờ.

1. **Máy EC2 trên Console:** trang Instances có Instance ID, State, Instance type, vùng `us-east-1`. Thêm trang
   EventBridge Scheduler có hai lịch.
2. **Định danh máy trong terminal SSH** (một ảnh):

   ```bash
   hostnamectl | sed -n '1,3p'
   T=$(curl -s -X PUT http://169.254.169.254/latest/api/token -H 'X-aws-ec2-metadata-token-ttl-seconds: 60')
   curl -s -H "X-aws-ec2-metadata-token: $T" http://169.254.169.254/latest/meta-data/instance-id; echo
   docker ps --format '{{.ID}}  {{.Names}}  {{.Status}}'
   ```

3. **Giao diện Airflow** (qua đường hầm SSH):
   - Grid của `retail_batch_pipeline` có lượt 08:00 xanh.
   - Trang chi tiết một task instance có trường **Hostname**. Đó là ID container `airflow-scheduler`, khớp cột ID của
     `docker ps` ở ảnh 2.
4. **Dòng `run_history`:** kết quả lệnh `history` ở bước 9, chạy trên EC2, có lượt theo lịch của ngày.
5. **Log DAG:** log task `prepare_snapshot` của lượt 08:00 (dòng bỏ qua hoặc đạt). Log hai task của `sao_luu_hang_ngay`
   có dòng JSON kết quả, gồm `sha256` và `kiem_sha256: khop`.
6. **File sao lưu + SHA:**

   ```bash
   sudo ls -l /home/retail/retail-analytics/backups
   sudo sh -c 'cd /home/retail/retail-analytics/backups && sha256sum -c sao_luu_<yyyymmdd>.tar.gz.sha256'
   ```

   Thêm ảnh thư mục `pipeline_landing/backups` trong Databricks Catalog có cùng tên file.
7. **Khôi phục thử:** màn hình `khoi_phuc_thu.sh` ra `ĐẠT`.
8. **Tự bật/tắt:** EC2 → Instances → `retail-airflow` → tab Monitoring (CPU theo giờ) hoặc CloudTrail → Event history lọc
   `StartInstances`/`StopInstances`. Thêm dòng `TẮT` trong `journalctl -u retail-tat-khi-xong`.

**Checklist các ngày chạy** (điền mỗi ngày, ít nhất 3 ngày liên tiếp trước khi viết vào báo cáo):

| Ngày | Máy bật 07:45 | Lượt 08:00 (`history`: bo_qua/dat/loi) | Sao lưu 09:15 (file + SHA khớp, có trên Volume) | Máy tự tắt lúc | Ghi chú |
|---|---|---|---|---|---|
| | | | | | |
| | | | | | |
| | | | | | |
