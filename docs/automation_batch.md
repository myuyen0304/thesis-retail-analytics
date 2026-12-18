# Automation batch: snapshot → dbt → quality gate → publish

Triển khai 2026-10-11 cho mốc automation của kế hoạch GĐ1/GĐ2. Không đổi công thức R/G và grain.
Giữ nguyên baseline dự báo cũ. XAI, RAG và Kafka chưa nằm trong implementation này. Stage dự báo thêm ngày 2026-10-15, xem mục "Stage dự báo" bên dưới.

## Kiến trúc đã triển khai

`scripts/pipeline/cli.py` chạy độc lập hoặc qua DAG `retail_batch_pipeline`:

```mermaid
flowchart LR
  A[14 CSV] --> B[Snapshot Parquet bất biến]
  B --> C[Raw riêng của release]
  C --> D[dbt build trong namespace riêng]
  D --> E{Đủ test và đối soát?}
  E -->|Đạt| F[Kiểm quyền và query reader]
  F --> G[Đổi con trỏ phiên bản]
  G --> H[App và AI đọc cùng một release]
  E -->|Lỗi| I[Giữ phiên bản tốt trước]
```

- Snapshot kiểm chính xác header, số dòng, số field, SHA-256 và `_src_row` theo record CSV, kể cả ô xuống dòng.
- Namespace: `r_<release_id>_raw/staging/intermediate/marts/reporting/ops`. Mặc định không truyền `release_id` thì dbt giữ schema cũ.
- DuckDB dựng file riêng từng run; Databricks dựng bảng/schema riêng từng release. Các bản `ready` không được rebuild.
- Quality gate yêu cầu full build, đủ mọi model/seed/test trong manifest, cùng invocation và mọi node/hook đạt. Không hardcode 217 thành số test: lần nghiệm thu có 158 test, tổng 217 node gồm model/seed/hook.
- Đối soát G/COGS từng ngày với `sales.parquet`. Trên cloud còn so từng dòng 33 relation nghiệp vụ với bản DuckDB mới dựng từ cùng snapshot/code, tái sử dụng comparator hiện hành.
- Registry gồm các bản đã đạt kiểm dữ liệu và con trỏ `active`. Bản qua kiểm dữ liệu chỉ được trở thành `active` sau kiểm reader. Cloud cập nhật một payload trong `retail_control.state` bằng version compare-and-swap; local dùng JSON thay thế nguyên tử dưới writer lock.
- Các quyền reader được cấp từng relation sau kiểm dữ liệu. Guard cho phép whitelist của các bản đã kiểm, bao gồm bản cũ để các lượt đang chạy và rollback tiếp tục hoạt động; không cho đọc raw/candidate chưa kiểm.
- App giữ một release mỗi rerun; chat giữ cùng release qua nhiều tool. Cache chứa `release_id`; evidence chứa snapshot, code và run. Chế độ cũ vẫn là mặc định cho tới khi bật `RETAIL_RELEASE_MODE=versioned`.

## Stage dự báo (B2b, thêm 2026-10-15; tách thành stage riêng 2026-10-18)

### B4a: dữ liệu phân rã model (S5; xong 2026-10-19, commit `8dc6a9a`…`ab57f39`; lên cloud ở S6)

Stage dự báo nay ghi thêm `forecast_explain.parquet` cho model chính LightGBM. Mỗi dòng là một ngày dự báo × nhóm biến:
`base_log + tổng contribution_log = log(yhat)` cho từng ngày; `multiplier = exp(contribution_log)` là hệ số nhân
riêng, **không cộng các multiplier hay quy đổi mỗi phần thành VND cộng được**. Nhóm gồm mùa vụ, đầu/cuối tháng,
từng đợt khuyến mãi, chế độ sau 2018, năm chẵn/lẻ. Đây là **phân rã model, không phải nguyên nhân**. Stage dùng
`pred_contrib=True` của chính booster đã dự báo G, không train lại để giải thích. Nếu luật chọn ứng viên khác LightGBM,
bảng giải thích rỗng và không mượn phân rã của model khác. `rpt_forecast_explain` nằm trong `reporting` và chỉ bật khi
có `forecast_path`; test `assert_rpt_forecast_explain` nằm trong quality gate. Parquet mới nằm trong hash stage và
`code_version`, còn các bản cũ thiếu bảng này được giữ bằng quyền đọc tùy chọn (`ai_optional_relations`,
`app_optional_relations`, `tools.OPTIONAL_RELATIONS`). Tool `explain_forecast` thuộc S7, chưa làm.

**PM chạy việc nặng (PowerShell tại root, không chạy song song phiên sửa code khác):**

```powershell
Set-Location D:\retail-analytics
$env:PYTHONUTF8 = '1'
$runId = 's5-20261019-01'
.venv/Scripts/python.exe -m scripts.pipeline.cli run --target duckdb --root warehouse/pipeline-s4 --snapshot-id 5bd9a84aaf73 --run-id $runId
if ($LASTEXITCODE -ne 0) { throw "Pipeline S5 lỗi: xem warehouse/pipeline-s4/runs/$runId/failure.json và history.jsonl" }
$ctx = Get-Content -Raw -Encoding utf8 "warehouse/pipeline-s4/runs/$runId/context.json" | ConvertFrom-Json
$meta = Get-Content -Raw -Encoding utf8 "warehouse/pipeline-s4/runs/$runId/forecast/forecast_meta.json" | ConvertFrom-Json
$ctx | Select-Object run_id, stage, target, release_id, snapshot_id, code_version, quality
$meta | Select-Object primary, rows_daily, rows_explain, model_version, seconds
```

Dấu hiệu xong: exit 0; `stage=published`; `quality.daily_rows=3833`; `rows_explain > 0`; manifest có
`rpt_forecast_explain` và `assert_rpt_forecast_explain` thành công. Gửi Codex `run_id` và `release_id` để đọc
artifact, kiểm một ngày bằng query độc lập, rồi mới thử rollback. Bản cũ ở cùng root là
`e9e6f92f221942c2bcfcbbcf` (S4); **chỉ rollback sau khi đã giữ `release_id` mới**. Bản local mặc định
`warehouse/pipeline` và cloud không đổi khi dùng root này.

Notebook cùng module có cell §8.1. PM chạy toàn bộ từ root bằng Jupyter rồi lưu notebook; nếu dùng PowerShell:

```powershell
Set-Location D:\retail-analytics
$env:PYTHONUTF8 = '1'
.venv/Scripts/python.exe scripts/ops/run_forecast_notebook_s5.py
```

Trước khi coi notebook đạt, kiểm cell §8.1 in `Số ngày: 548`, số nhóm và `lệch log lớn nhất < 1e-7`;
file output nằm ở `warehouse/pipeline-s4/so_sanh_model_s5_chay.ipynb` (không ghi đè notebook nguồn của myuyen).
Lệnh dùng kernel `python3` ghi trong notebook và cố định working directory là root để `DATA='data'` đúng.
PM đã chạy lệnh notebook; Codex đã đọc output và lưu vào notebook nguồn để Claude review.

**Kết quả local PM chạy 2026-10-19:** lệnh PowerShell bị tách ở `--run-id`, nên run thực tế là `s5-`
(không ảnh hưởng dữ liệu); không cần chạy lại để đổi tên. Root `warehouse/pipeline-s4`, snapshot `5bd9a84aaf73`,
release `31195a92fa8d4492a99fcd01`, `code_version` `96d9862232bf028ef248d43e7a9825d148b161fe2066184728f96142c8c91ebe`,
`model_version` `b9d99cf84801`. `context.json` ghi `stage=published`, `quality.daily_rows=3833`, `cloud_parity=false`;
`run_results.json` ghi 63 node `success`, 162 test `pass`, gồm `assert_rpt_forecast_explain`. Metadata dự báo:
`lgbm_full/direct`, 8.220 dòng dự báo, 546 dòng backtest, **5.480 dòng phân rã = 548 ngày × 10 nhóm**;
32 lần fit, 2 lần dùng cách tối ưu dự phòng. Hai `ConvergenceWarning` trên màn hình không làm run lỗi;
`check_convergence` và quality gate đều đạt. Đối chứng độc lập ngày 15/08/2023 bằng query bảng reporting
và parquet stage: `base_log + Σcontribution_log = 14,583764401199444`, `ln(yhat) = 14,583764401199439`,
`yhat = 2.155.998,2540469267` đồng. Chạy rollback CLI về bản S4 `e9e6f92f221942c2bcfcbbcf`: lịch sử `s5-check-old`
ghi `dat`, chat `service.run_turn` với provider giả trả `ok` cho câu PS và dự báo; rollback trở lại S5 với
`s5-check-new` cũng `dat`, con trỏ hiện là S5. Cả hai bản trả G dự báo 08/2023 bằng `74.151.832,3808278` đồng.
Claude đối chứng trực tiếp hai bản `e9e6f92f221942c2bcfcbbcf` (S4) và `31195a92fa8d4492a99fcd01` (S5):
**8.220 dòng dự báo trùng nhau**, `|Δyhat| = |Δcogs_yhat| = 0` và `is_primary` không đổi.
`model_version` đổi từ `3ac33fc83143` sang `b9d99cf84801` chỉ vì hash code dự báo đổi; số dự báo không đổi.
Kiểm thử `test_chat_tron_luot_sau_khi_them_relation_tuy_chon_van_doc_ban_cu` dùng DuckDB, nơi không có cấp quyền,
nên không chứng minh guard hay rollback an toàn trên Databricks. Kiểm quyền và rollback trên cloud thuộc S6.
Notebook output `warehouse/pipeline-s4/so_sanh_model_s5_chay.ipynb`: 44 cell, cả 22 cell code đã chạy,
không có cell lỗi. Cell §8.1 (`b4a-explain-proof`, execution 22) in **548 ngày, 10 nhóm, sai lệch log lớn nhất
4,796163466380676×10⁻¹⁴**, nhỏ hơn ngưỡng 10⁻⁷; notebook nguồn đã lưu output này. Hai cảnh báo khi khởi động
kernel trên Windows (selector thread của `zmq`, TCP không mã hóa trên máy local) không làm notebook lỗi.
Ngày 2026-10-19, PM chạy với Docker bật: `pg_ai_readonly_role.py` cấp quyền cho **14 bảng/view** và guard đạt;
`test_ai_tools.py` đạt **195 passed, 0 skip**.
**Databricks và LLM thật chưa chạy**; S6/S7 xử lý riêng.

Từ 2026-10-18 (S2 trong `giao_viec_theo_so_do.md`), dự báo là stage riêng `forecast` của CLI, ứng với task Airflow
`forecast_train_score`. Stage này chạy sau `prepare`, trước `build`, đúng dòng DAG trên sơ đồ kiến trúc. Trước ngày đó dự
báo chạy bên trong `build`. `forecast_stage` (`scripts/pipeline/cli.py`) gọi `scripts/forecast/stage.py`:
- đọc `sales`, `promotions`, `sample_submission` từ parquet của snapshot;
- chạy backtest ba fold cho 12 ứng viên và 3 mốc, áp luật chọn của `docs/hop_dong_du_bao.md` §5, rồi train bản cuối tới ngày thực tế cuối.
  Code nằm ở `scripts/forecast/core.py`, cùng code notebook `notebooks/04_forecasting/so_sanh_model.ipynb` dùng;
- ghi `forecast_daily.parquet`, `forecast_backtest.parquet`, `forecast_explain.parquet`, `forecast_meta.json` vào `<root>/runs/<run_id>/forecast/`.
  Retry cùng run dùng lại kết quả nếu khớp snapshot, `model_version` (hash `scripts/forecast/*.py`) và hash file.

dbt nhận thêm var `forecast_path` và dựng `reporting.rpt_forecast_daily`, `reporting.rpt_forecast_backtest`,
`reporting.rpt_forecast_actual` (số thực tế G, COGS theo ngày cho trang Dự báo, thêm 2026-10-15),
`reporting.rpt_forecast_explain` (B4a), cùng test `assert_rpt_forecast`, `assert_rpt_forecast_actual` và
`assert_rpt_forecast_explain` trong quality gate. Không có var này (build thường) thì bốn model và ba test tắt, số node không đổi.
`scripts/forecast` nằm trong `code_version()`: đổi code dự báo thì pipeline tạo bản mới.

- **Thứ tự và trạng thái run** (từ 2026-10-18):
  - `prepare` → `forecast` → `build` → `validate` → `publish`; lệnh `run` chạy đủ năm stage.
  - `forecast` cần run ở trạng thái `prepared` và ghi `forecasted`; gọi lại khi đã xong thì trả ngay.
  - Run bị bỏ qua (cùng snapshot và code với bản đang phục vụ) thì `forecast` cũng bỏ qua, không train.
  - `forecast` không mở kết nối cloud và không đọc registry.
- **`build` không train:**
  - Chưa có `forecasted` thì báo lỗi "chạy forecast trước build" (exit 2).
  - Có rồi thì kiểm lại kết quả trước dbt (`check_forecast`): `forecast_meta.json` khớp snapshot và `model_version`, ba file
  parquet đúng hash. Lệch thì báo chạy lại stage forecast.
  - Bước chặn dựng lại bản `ready` vẫn chạy trước mọi kiểm khác.
- **Run đang dở từ trước 2026-10-18:** `code_version` gồm `scripts/pipeline`, nên run prepare bằng code cũ gặp lỗi
  "Code đổi giữa các stage; tạo run_id mới". Phải tạo run_id mới.
- **Lỗi hợp đồng** (fit không hội tụ, tháng 8/2023 không đạt, COGS/G ra ngoài khoảng lịch sử): `ValueError`, exit 2, Airflow không retry.
  `failure.json` ghi stage `forecast`, run giữ trạng thái `prepared`.
- **Thời gian:** stage dự báo chạy 956 giây trong lần nghiệm thu local `b2b-01` (`forecast_meta.json`). Máy bận thì lâu hơn.
  Task `forecast_train_score` có `execution_timeout` 45 phút; các task khác tối đa 65 phút.
  - Mỗi task dừng CLI bằng timeout của subprocess, đặt thấp hơn `execution_timeout` của chính task: 2.640 giây cho task
    dự báo, 3.800 giây cho task khác. Nhờ vậy tiến trình CLI dừng trước khi Airflow cắt task, và không còn giữ
    `writer.lock` khi retry.
  - Test AST kiểm điều này cho mọi task.
- **Databricks:** `runtime.ingest_forecast` tải ba parquet lên Volume rồi tạo `r_<id>_raw.forecast_*` cho dbt. B4a **chưa chạy** trên workspace.
- **Docker:** image cần statsmodels, lightgbm, holidays, scipy (`deploy/airflow/requirements-pipeline.txt`) và `libgomp1` (Dockerfile).
  Image dùng Python 3.12, máy Windows dùng 3.13. **Đã build và chạy DAG 2026-10-15** (kết quả ở dòng nghiệm thu `b3c-docker-02` bên dưới).
  Lần chạy đầu (`b3c-docker-01`) dừng ở stage dự báo vì thư viện `holidays` đặt tên ngày lễ theo biến `LANG`
  (image có `LANG=C.UTF-8` nên trả tên tiếng Việt); `scripts/forecast/core.py` nay cố định `language='en_US'`.
- **Quyền đọc bảng dự báo** (cập nhật 2026-10-15): bảng tùy chọn, không vào danh sách bắt buộc. Chat: var `ai_optional_relations`
  (hai bảng dự báo B3a/RV04 và bảng phân rã B4a). App: var `app_optional_relations` (ba bảng trang Dự báo, gồm `rpt_forecast_actual`, RV11, và bảng phân rã B4a).
  `consumers()` gộp chúng vào danh sách reader; `present()` chỉ cấp quyền / thử đọc bảng có trong bản, nên rollback về bản trước B2b
  vẫn chạy. Đường cloud (GRANT + thử đọc bằng chính app SP) **chưa chạy** trên workspace.

Nghiệm thu local 2026-10-15 (`b2b-01`, snapshot `5bd9a84aaf73`, release `4a117159e10b4362ac7f6c7b`): dbt 220/220 đạt;
stage chọn `lgbm_full / direct`, dự báo và 45 điểm ứng viên × fold khớp notebook; thử gắn tay sai ứng viên chính thì `assert_rpt_forecast` báo lỗi;
rollback về release `6f8654fb4b4348c483a78b64` (trước B2b) rồi trở lại release mới đều chạy.

Nghiệm thu local 2026-10-15 (`b3b-01`, cùng snapshot, release `fc14b8a2f5a24ff99a434d7c`): thêm `rpt_forecast_actual` và test `assert_rpt_forecast_actual`, dbt 222/222 đạt; dự báo và backtest trùng `b2b-01` (sai khác 0), stage dự báo chạy 425 giây.

Nghiệm thu Airflow Docker 2026-10-15 (DAG run `b3c-docker-02`, pipeline run `9aa80137c3adf8d7f1e341e8`, target duckdb, cùng snapshot,
state riêng `warehouse/pipeline/docker`): bốn task đạt, dbt 222/222 (gồm `assert_rpt_forecast`, `assert_rpt_forecast_actual`), `rpt_forecast_daily` / `rpt_forecast_actual` / `rpt_forecast_backtest` có 8.220 / 3.833 / 546 dòng, publish release `2dfcef8f75e04d01bab89cfa`; build gồm stage dự báo chạy khoảng 5 phút
(stage dự báo 268 giây). Image này build trước khi sửa RV12 (`ai_explain`) và trước `scripts/ops/so_sanh_du_bao.py`: **build lại image trước khi chạy `--target databricks`**, để `code_version` của bản cloud khớp code sẽ merge. Notebook `so_sanh_model.ipynb` chưa chạy lại sau khi sửa `core.py`. So với `b3b-01` (Windows, Python 3.13):
- cùng ứng viên chính `lgbm_full / direct`, cùng bước luật (bước 2); không ứng viên nào vào vùng hòa 1%
  (`blend_full / direct` cách 1,34%, `lgbm_full / ratio` cách 1,43%; ở Windows là 1,31% và 1,22%);
- dự báo điểm G và COGS của mọi ứng viên LightGBM, bản gộp và các mốc **trùng tuyệt đối**; tổng tháng của model chính trùng (08/2023: 74.151.832);
- lệch nhỏ ở: điểm backtest của LightGBM (điểm ngày tối đa 0,15%), biên khoảng 80% (tính từ sai số backtest; model chính lệch tối đa khoảng
  11 nghìn đồng một ngày), dự báo SARIMAX (bộ tối ưu: 1 lần fit phải dùng phương án dự phòng, Windows 2 lần; `sarimax_2019` lệch tối đa 859 đồng một ngày).
Vì vậy số dự báo trên cloud có thể lệch bản local ở biên khoảng và SARIMAX; so theo từng cột như trên, không chỉ so tên ứng viên thắng.
Chạy lại phép so: `.venv/Scripts/python.exe -m scripts.ops.so_sanh_du_bao warehouse/pipeline/runs/b3b-01 warehouse/pipeline/docker/runs/9aa80137c3adf8d7f1e341e8`
(đọc hai bộ parquet và `forecast_meta.json` của stage, không ghi file).

## Chạy local Windows

Từ root, môi trường `.venv` và 14 CSV đã có:

```powershell
.venv/Scripts/python.exe -m scripts.pipeline.cli run --run-id demo-01
```

Chạy lại với run-id mới và cùng nguồn/code: bỏ qua rebuild. Truyền `--force` để tạo release mới phục vụ diễn tập.
Chạy lại cùng run-id là resume/retry, không phải yêu cầu tạo bản mới. Code thay đổi giữa các stage thì phải dùng run-id mới.
Phát lại snapshot: `--snapshot-id <12-hex>`, chỉ đọc snapshot trong `<root>/snapshots/`.

Để app local đọc bản công bố:

```powershell
$env:RETAIL_RELEASE_MODE = 'versioned'
$env:RETAIL_BACKEND = 'duckdb'
$env:RETAIL_RELEASE_STATE = 'D:/retail-analytics/warehouse/pipeline/state.json'
.venv/Scripts/python.exe -m streamlit run apps/retail_app/app.py
```

Khôi phục một `release_id` đã đạt kiểm tra:

```powershell
.venv/Scripts/python.exe -m scripts.pipeline.cli rollback --run-id rollback-demo --release-id <24-hex>
```

Không xóa release đang phục vụ hoặc còn người đọc. Mốc này chưa tự dọn lịch sử release.

## Airflow Docker

```powershell
docker compose --env-file .env.airflow.local -f docker-compose.airflow.yml build
docker compose --env-file .env.airflow.local -f docker-compose.airflow.yml up -d airflow-api airflow-scheduler airflow-dag-processor
```

Metadata DB riêng, không dùng/xóa PostgreSQL DWH hiện có. UI chỉ bind `127.0.0.1:8080`.
**Đổi 2026-12-17 (d2):** compose không còn giá trị mặc định cho secret (trước đây `admin/admin`, JWT mẫu, DB `airflow/airflow`).
User/mật khẩu admin, JWT secret và mật khẩu Postgres metadata lấy từ `.env.airflow.local` (mẫu: `.env.airflow.example`);
thiếu biến nào thì compose dừng. Mọi lệnh compose phải có `--env-file .env.airflow.local`. Chi tiết: `docs/quan_ly_secret.md`.
File mật khẩu nằm trong volume local tại `/opt/airflow/logs/passwords.json`.

DAG gồm năm task: `prepare_snapshot` → `forecast_train_score` → `ingest_and_dbt_build` → `quality_and_reader_gate` →
`publish_release` (từ 2026-10-18; trước đó bốn task, dự báo nằm trong `ingest_and_dbt_build`).
Dựng image từ bản xuất sạch (`git archive` của một commit), không dùng `docker compose build` (context là thư mục làm việc có
thể đang có thay đổi chưa commit). Lệnh dựng: mục Databricks S6 bên dưới.
Mặc định DAG paused, schedule tắt và target `duckdb`. Trigger thủ công từ UI với target/snapshot_id/force.
Chỉ sau nghiệm thu mới đặt `RETAIL_PIPELINE_SCHEDULE_ENABLED=true` trong `.env.airflow.local`, recreate dịch vụ và unpause:
lịch 08:00 Asia/Ho_Chi_Minh, không catchup, tối đa một DAG run. Laptop/Docker phải đang hoạt động: máy tắt lúc 08:00 thì lượt
đó bị lỡ, bản đang phục vụ giữ nguyên.

**Target của lịch (PM chốt 2026-10-19: databricks).** Lịch không truyền được conf, nên target mặc định đọc từ
`RETAIL_PIPELINE_DEFAULT_TARGET` (`duckdb` khi không đặt; commit `4641d5a`). Máy demo đặt `databricks`:
- lịch 08:00 chạy production; snapshot và `code_version` trùng bản đang phục vụ thì run `bo_qua` ngay ở prepare;
- code nằm cố định trong image, nên code mới chỉ lên production khi có người dựng lại image từ một commit;
- trigger tay không chọn target cũng chạy production; muốn chạy local phải chọn `target=duckdb`;
- dựng image thử nghiệm (như image D3) thì phải dựng lại image thật trước 08:00 hôm sau; lỡ quên thì gate chặn, tốn một lần build cloud;
- lần đầu bật lịch, Airflow chạy ngay mốc 08:00 vừa qua (2026-10-19: run `scheduled__2026-10-19T01:00:00+00:00`, lúc đó target
  còn là duckdb, publish bản local `4559c2dd…`).
- Nghiệm thu 2026-10-19: image dựng từ `d957e85` (`code_version` vẫn `96d98622…`, thư mục DAG không nằm trong phần băm);
  trigger `dbx-airflow-s6-lich-01` **không kèm conf** (pipeline run `3361fa5d08d22411e808a210`): `context.json` target
  `databricks`, stage `skipped`, `expected_active` `ccde5a5e…`; 5 task `success` trong khoảng 1 phút 40 giây, lịch sử cloud
  5 dòng `bo_qua`; bản đang phục vụ không đổi. Đây là điều lịch 08:00 làm mỗi ngày khi dữ liệu và code không đổi.

Hướng mở rộng (chưa làm): điều phối không phụ thuộc máy bật, bằng Databricks Jobs hoặc Airflow có quản lý.

Airflow dùng `warehouse/pipeline/docker` để tách state khỏi chạy CLI Windows. Muốn app host đọc kết quả Docker,
đặt `RETAIL_RELEASE_STATE` tới `warehouse/pipeline/docker/state.json`; artifact được giải qua đường dẫn tương đối.

## Databricks: chạy lần đầu trên workspace 2026-10-17

**Lần chạy thật đầu tiên** (2026-10-17, run `dbx-20261017-01`, release `cfe19211211e420abdfcabb3`, snapshot `5bd9a84aaf73`, code `153630d` (`code_version` `a974443dbfe90c84…`), catalog `retail_lab`, warehouse serverless của workspace `retail-dev`):
- Chạy bằng CLI trên máy Windows, từng stage `prepare` → `build` → `validate` → `publish`, không dùng `run`, để dừng kiểm được giữa validate và publish. Biến môi trường nạp từ `.env.airflow.local`.
- `.venv` chỉ có adapter duckdb, `.venv-databricks` chỉ có adapter databricks, mà pipeline gọi một dbt cho cả hai target. Đã cài thêm `dbt-duckdb==1.11.0` vào `.venv-databricks` (thử khô: chỉ thêm đúng gói này) và đặt `RETAIL_DBT_EXECUTABLE=.venv-databricks/Scripts/dbt.exe`. Image Airflow đã có cả hai adapter (`deploy/airflow/requirements-pipeline.txt`).
- Thời gian: prepare 49 giây, build 1.420 giây (stage dự báo 747 giây), validate 437 giây, publish 108 giây.
- Kết quả:
  - dbt 222/222 trên DuckDB đối chứng và 222/222 trên Databricks;
  - G / COGS 3.833 ngày trên cloud khớp `sales.parquet` của snapshot;
  - parity từng dòng 36 relation marts / reporting khớp;
  - cấp quyền và thử đọc bằng chính SP app (`retail-web-ro`) và SP AI (`retail-ai-ro`) đạt, kể cả kiểm quyền thừa;
  - registry `retail_control.state` trên cloud: active = `cfe19211211e420abdfcabb3`, status `ready`.
- Bảng dự báo của bản mới: `rpt_forecast_daily` 8.220, `rpt_forecast_backtest` 546, `rpt_forecast_actual` 3.833 dòng; model chính `lgbm_full / direct`; tổng G dự báo 08/2023 là 74.151.832, như bản local.
- Giữa validate và publish đã kiểm bước 3 dưới đây bằng test: `RETAIL_TEST_DATABRICKS=1 pytest apps/retail_app/tests/test_ai_databricks.py` (SP AI, chế độ cũ, code `153630d`): 124/124 đạt. Một ca lỗi kết nối thoáng qua, chạy lại đạt. Test mất 72 phút, vì mỗi tổ hợp tool đăng nhập và đọc lại quyền từ đầu.
- **Sự cố sau publish (2026-10-17):** sau khi PM bật `RETAIL_RELEASE_MODE = "versioned"`, chat public báo "Không đọc được danh sách nhóm… (GuardError)" ở mọi câu có số, kể cả câu PS. Tool vẫn đọc đúng bản mới. Nguyên nhân: `tools.known_groups` mở phiên đọc không kèm `OPTIONAL_RELATIONS`, nên quyền đọc `rpt_forecast_*` mà pipeline cấp cho SP AI bị guard coi là quyền thừa. Lỗi này có ở cả chế độ cũ, ngay từ khi validate cấp quyền. Test `test_databricks_tra_cung_so_duckdb` chỉ gọi `tools.run`, không chạy trọn một lượt chat, nên không bắt được. Sửa ở `20aa3f5`, test ở `6335164`. Từ nay, sau khi cấp quyền hoặc bật versioned, kiểm bằng một lượt chat trọn vẹn: `service.run_turn` trên backend `databricks` với provider giả, gồm một câu dự báo và một câu PS. Test `test_ai_databricks.py` chỉ gọi tool, nên không đủ.
- Tài khoản cá nhân của PM không có `USE SCHEMA` trên `retail_control`, vì writer tạo schema này. Muốn đọc registry thì dùng writer hoặc SP reader.
- Bước 3–4 xong (sau bản sửa sự cố bên dưới): PM bật `RETAIL_RELEASE_MODE = "versioned"` trong Secrets và Reboot sau bản sửa `6335164`; 19:42 chat public trả lời "Dự báo doanh thu tháng 8/2023" ra 74.151.832 VND, nhãn dự báo, LightGBM, `model_version` 3ac33fc83143, đọc Databricks (ảnh PM gửi).
- **Chạy cloud qua Airflow Docker đạt** (2026-10-17):
  - run Airflow `dbx-airflow-20261017-01`, pipeline run `de80c263dce23aec44d70c44`, release `b25b3e471bae45768a79e4a2`;
  - image dựng từ bản xuất sạch của commit `532b240`; `code_version` `660b2aff…`;
  - 4/4 task đạt trong 22 phút 34 giây (build 13 phút 34 giây, trong đó stage dự báo 321 giây; validate 6 phút 16 giây);
  - dbt 222/222 trên cả hai target; G / COGS 3.833 ngày khớp; parity 36 relation;
  - model chính `lgbm_full / direct`, `model_version` `3ac33fc83143`, như bản `cfe19211…`;
  - so với bản `cfe19211…`: dự báo điểm của model chính trùng; khoảng 80% lệch ≤ 0,3%; điểm backtest lệch ≤ 1,03%, thứ hạng
    không đổi (lần so Docker / Windows ngày 2026-10-15 là ≤ 0,15%; chưa rõ vì sao lần này lớn hơn).
- **Rollback trên cloud đạt** (2026-10-17): chạy trong container Airflow (`--root warehouse/pipeline/docker --target databricks`).
  - `b25b3e47…` → `cfe19211…` → `b25b3e47…`; sau mỗi lần đổi, app (SP `retail-web-ro`) và chat (SP `retail-ai-ro`, một lượt
    `service.run_turn` trọn vẹn) đọc đúng bản; R 2019 và G dự báo 08/2023 không đổi.
  - Chạy lại cùng lệnh rollback thì version của registry không đổi.
  - Mã bản không có trong registry thì bị từ chối. Lúc chạy cloud lệnh báo `KeyError` thô, exit 1; đã sửa 2026-10-17 (`2c067ac`, test `b5aa37c`): giờ lệnh báo một câu rõ, nêu mã gõ sai và các bản rollback được, exit 2, registry không đổi.
  - Chi tiết từng lệnh: [ghi_chu_l2_airflow_rollback_20261017.md](ghi_chu_l2_airflow_rollback_20261017.md).
- Chưa làm (lúc đó): cố ý làm hỏng quality gate trên cloud; bật lịch Airflow. Cả hai đã làm ở S6 bên dưới.

### Databricks S6: lên cloud cho S2–S5 (2026-10-19)

Code `ab57f39` (S1–S5 đã push), `code_version` `96d9862232bf…` = run local `s5-` (release `31195a92…`, mốc đối chứng).
Catalog `retail_lab`, workspace `retail-dev`. Claude chạy các lệnh; lệnh trigger và rollback lên production bị auto mode của
Claude Code chặn thì PM chạy file `.ps1` (luật 7). Runbook chi tiết: `warehouse/pipeline/runbook_s6.md` (không commit).

- **Trước khi chạy (luật 6):** PM Reboot bản public; trang Sức khỏe hiện `b25b3e47…`, giờ công bố "chưa ghi" (bản công bố
  trước S3). `kiem_sau_doi_ban.py` (code `ab57f39`, SP thật của bản public) trên `b25b3e47…`: ĐẠT, tức đường "bảng tùy chọn chưa
  có" (`rpt_forecast_explain`) chạy được. Bản Databricks Apps `retail-analytics`: compute STOPPED.
- **Image:** dựng từ `git archive` của `ab57f39`; `code_version` trong container = `96d98622…`; DAG 5 task, không lỗi import.
  Bẫy: `airflow-dag-processor` phải được dựng lại cùng hai service kia (lần này nó đã tắt từ 10-17, còn image cũ); DAG đã
  serialize trong metadata DB phải có 5 task. Dán lệnh dài vào PowerShell dễ bị gãy dòng, nên dùng file `.ps1`.
- **Chạy DAG target databricks** (run Airflow `dbx-airflow-s6-20261019-01`, pipeline run `a0f8002cc96392f0d754f815`,
  release `ccde5a5e21c54e9e9054066f`), 5/5 task đạt trong khoảng 25 phút:

  | Stage | Thời gian | Kết quả |
  |---|---|---|
  | prepare | 65 giây | snapshot `5bd9a84aaf73`, hợp đồng S4 đạt, `expected_active` `b25b3e47…` |
  | forecast | 231 giây | `lgbm_full / direct`, `model_version` `b9d99cf84801`, `rows_daily` 8.220, `rows_explain` 5.480 |
  | build | 8 phút | dbt DuckDB 225/225 và Databricks 225/225 (63 model, 162 test), có `rpt_forecast_explain` và `assert_rpt_forecast_explain` |
  | validate | 10 phút | `daily_rows` 3.833, `relations_checked` 37, `cloud_parity` true; thử đọc bằng SP app và SP AI, kiểm quyền thừa: đạt |
  | publish | 74 giây | active cloud `b25b3e47…` → `ccde5a5e…`; `run_history` có 5 stage `dat` |

  - So dự báo với `s5-` (Python 3.12 Docker và 3.13 Windows): `yhat`, `cogs_yhat` của model chính trùng 8.220/8.220 dòng,
    tổng tháng G / COGS lệch 0%; điểm backtest lệch ≤ 0,15%, thứ hạng không đổi; cận khoảng 80% LightGBM lệch tối đa khoảng
    19 nghìn mỗi ngày.
  - Sau publish: `kiem_sau_doi_ban.py ccde5a5e…` ĐẠT (R 2019 = 864.329.801,94; G dự báo 08/2023 = 74.151.832,38; hai câu chat
    `ok`, bằng chứng mang `ccde5a5e…`). Trang Sức khỏe public: mã `ccde5a5…`, công bố 14:34 19/10/2026, test 162/162.
- **Rollback trên cloud** `ccde5a5e…` → `b25b3e47…` (`s6-rb-01`) → `ccde5a5e…` (`s6-rb-02`): cả hai `dat`; kiểm sau khi về bản
  mới: ĐẠT. Một lần chạy chồng lên `s6-rb-01` bị `writer.lock` chặn (`loi BlockingIOError`, không đổi gì): khóa ghi hoạt động đúng.
- **D3, cố ý làm hỏng quality gate** (run Airflow `dbx-airflow-s6-gatehong-01`, pipeline run `7a6e983c1f54b13c98c7e236`):
  - image riêng từ bản xuất `ab57f39` thêm test singular `assert_s6_gate_thu_hong` chỉ fail khi `target.type = 'databricks'`
    (không commit); `code_version` `b5f77383…`;
  - DuckDB 226/226 đạt, kể cả test này; Databricks 225 đạt + đúng 1 fail là test này: lỗi nằm ở phía cloud, không phải DuckDB;
  - task `ingest_and_dbt_build` fail, `failure.json` stage `build`, `ValueError` → exit 2 → `AirflowFailException`, chỉ
    `attempt=1` (không retry); `quality_and_reader_gate`, `publish_release` `upstream_failed`; lịch sử cloud ghi `build loi`;
  - active cloud giữ `ccde5a5e…`, `kiem_sau_doi_ban.py` vẫn ĐẠT;
  - còn sót schema ứng viên `r_16bfafc5e5fb…_*` trên Databricks (D5: chưa dọn);
  - xong thì dựng lại image thật từ `ab57f39`, `code_version` `96d98622…`.
- **D2, bật lịch:** xem mục Airflow Docker ở trên (target databricks, commit `4641d5a`, `d957e85`).

Mô tả gốc của đường cloud (viết trước lần chạy thật):

Chép `.env.airflow.example` (trước 2026-12-17 là `deploy/airflow/env.example`) thành `.env.airflow.local`, điền writer M2M riêng và hai reader APP/AI.
Không gửi secret vào chat. CLI ngoài Docker nhận cùng biến môi trường; không tự đọc profile cá nhân.
Writer cần quyền tạo schema/table trong catalog, upload Volume và cấp quyền đọc các relation được công bố.
APP phải là danh tính giao diện sẽ thực sự sử dụng; AI là danh tính riêng đang dùng cho chat.

Pipeline cloud sẽ upload snapshot, build Databricks + DuckDB đối chứng, kiểm parity, cấp SELECT từng bảng,
rồi mở kết nối bằng chính reader và kiểm quyền thừa/thiếu trước khi đổi con trỏ. Không dùng Delta CLONE.
Chưa có writer nên không tạo/sửa tài nguyên cloud hoặc đổi cấu hình app public trong đợt này.

Khi triển khai cloud cần nghiệm thu quyền/view và rollback trên workspace thật trước khi bật chế độ versioned cho app.

### Thứ tự chuyển bản public sang chế độ versioned (sửa 2026-10-12)

Stage `validate` cấp cho SP AI quyền đọc bảng của bản mới và `retail_control.state`, **trước** khi app bật chế độ
versioned. Guard chế độ cũ của chat coi các quyền đó là quyền thừa và khóa chat, trừ khi nó đọc được registry và thấy
bản đó đã qua quality gate (`_release_scope` trong `apps/retail_app/dwh/guarded.py`). Code cũ không có bước đọc
registry, nên phải làm đúng thứ tự:

0. **Writer SP và cấu hình** (thêm 2026-10-15, PM chốt đưa dự báo lên production): tạo SP `retail-pipeline-writer`, secret OAuth,
   quyền `Can use` trên SQL warehouse, và `GRANT USE CATALOG, CREATE SCHEMA, MANAGE ON CATALOG retail_lab` (MANAGE để cấp quyền
   đọc cho reader; chưa thử trên bản Free). Điền `.env.airflow.local`: `RETAIL_PIPELINE_*` = writer; `RETAIL_APP_DBX_*` = SP của
   bản public `retail-web-ro` (pipeline cấp quyền và thử đọc bằng chính danh tính này); `RETAIL_AI_DBX_*` = SP của chat.
   Chạy CLI trên máy thì nạp file này vào biến môi trường. Hướng dẫn từng bước cho PM: `dwh_huong_dan_pm_ba.md` §9.
   **Đã làm 2026-10-15** bằng CLI (`service-principals create`, `service-principal-secrets-proxy create`, `warehouses
   update-permissions`, `grants update catalog`): `MANAGE` nhận được trên bản Free; writer đăng nhập OAuth M2M được. Secret hết hạn 2027-01-13.
1. Merge qua PR toàn bộ phần đọc theo bản phía app (mặc định tắt), không chỉ riêng guard: `dwh/releases.py`,
   `dwh/guarded.py` (`_release_scope`), `dwh/connection.py`, `ai_explain/tools.py`, `ai_explain/service.py`,
   `ui/common.py`. Rồi **Reboot** bản public trên Streamlit Cloud (push không tự cập nhật, xem
   `streamlit_cloud_deploy.md`). Bản Databricks Apps dùng chung SP AI: cũng phải lên code này, hoặc dừng hẳn.
2. Chạy pipeline target `databricks` tới `publish`. Pipeline cấp quyền đọc registry trước bảng của bản mới
   (`reader_grants` trong `scripts/pipeline/cli.py`), nên chat không bị khóa giữa chừng (chỉ còn khoảng hở rất ngắn
   giữa lệnh `USE SCHEMA retail_control` và `SELECT state`). Chạy qua Airflow thì trước đó phải
   `docker compose -f docker-compose.airflow.yml build` và tạo lại các service: image chép code lúc build, nên image cũ
   vẫn cấp quyền theo thứ tự cũ. Chạy CLI trên máy thì không cần bước này.
3. Hỏi chat public một câu và kiểm vẫn có số. Nếu chat báo "không đạt điều kiện chỉ đọc":
   - Mở khóa ngay: thu hồi của SP AI quyền `SELECT`/`USE SCHEMA` trên `r_<id>_reporting.*` và `retail_control`.
     Guard quay về luật cũ và đạt như trước khi chạy pipeline.
   - Rồi tìm nguyên nhân, thường là bước 1 chưa xong, hoặc SP AI không thấy `retail_control.state` trong
     `system.information_schema.tables`. Chưa rõ nguyên nhân thì chưa làm bước 4.
4. Đặt `RETAIL_RELEASE_MODE = "versioned"` trong **Settings → Secrets** (app tự khởi động lại). Kiểm evidence của chat
   có `release_id`.
5. Quay lại chế độ cũ: xóa biến đó. Schema `reporting.*` cũ và quyền cũ vẫn còn, app đọc lại như trước.

Chưa chạy trên workspace thật: các bước trên mới kiểm bằng test giả lập guard (`apps/retail_app/tests/test_releases.py`).

Một catalog chỉ có một writer deployment. Mọi CLI/Airflow của deployment phải dùng chung root/volume có writer lock;
không hỗ trợ nhiều writer trên các máy không chia sẻ lock. CAS bảo vệ công bố nhưng không thay lock cho từng stage.

## Giám sát (A4, bước S3, 2026-10-19)

PM chốt D1 = không (2026-10-18): app không hiện lần chạy lỗi. Lần lỗi xem bằng lệnh lịch sử của CLI và Airflow UI; app chỉ hiện
thẻ "bản đang phục vụ". Không cấp quyền mới cho SP reader.

- **Lịch sử lần chạy.**
  - CLI ghi một dòng cho mỗi stage (`prepare`, `forecast`, `build`, `validate`, `publish`) và mỗi lần `rollback`, dù đạt, bỏ qua hay lỗi.
    Ghi từ `scripts/pipeline/cli.py`, không từ callback Airflow, vì lần chạy cloud đầu chạy bằng CLI.
  - Trường: `run_id, stage, target, snapshot_id, code_version, release_id, started_at, finished_at, result, error_type`.
  - `result` là `dat` (stage tiến lên), `bo_qua` (run bị bỏ qua, hoặc stage đã xong từ trước khi chạy lại) hoặc `loi`.
    Rollback trùng bản đang phục vụ cũng ghi `bo_qua`. Rollback với mã bản gõ sai ghi `loi`, `error_type` `SystemExit`.
  - Không ghi SQL, token hay nội dung exception, như `failure.json`.
  - Local: `<root>/history.jsonl`, chỉ thêm dòng. Target `databricks`: ghi thêm bảng `retail_control.run_history`, do writer sở hữu và
    **không** grant cho SP reader (`reader_grants` chỉ cấp `retail_control.state`).
  - Lịch sử không nằm trong `r_<id>_ops`: bản lỗi không bao giờ được công bố nên không ai thấy. Lịch sử cũng không sửa bản ghi release
    trong registry.
  - Ghi lịch sử lỗi thì chỉ in cảnh báo ra stderr. Lỗi gốc của stage vẫn được ném lên, exit code không đổi; một lần publish đã đổi con
    trỏ vẫn báo đạt.
  - Xem: `.venv/Scripts/python.exe -m scripts.pipeline.cli history --root <root> --limit 20` (thêm `--target databricks` để đọc bảng
    cloud). Mới nhất ở trên; dòng ghi dở (máy tắt giữa chừng) bị bỏ qua.
- **Giờ công bố.**
  - `Registry.publish` (cả `rollback`) ghi `payload['active_since'] = {'release_id', 'at'}` cạnh con trỏ `active`, không trong bản ghi
    release (`register()` cấm sửa bản đã qua gate). Retry publish cùng bản không đổi giờ.
  - Ghi kèm `release_id`: code trước S3 (image cũ, bản public chưa Reboot) đổi con trỏ mà không ghi giờ, thì app thấy `active_since`
    chỉ bản khác và không hiện giờ sai.
- **Thẻ "Bản dữ liệu đang phục vụ"** trên trang Sức khỏe dữ liệu, chế độ versioned: mã bản, giờ công bố (giờ Việt Nam), tuổi của bản,
  snapshot, run đã dựng, `code_version` rút gọn.
  - Chỉ dùng thứ app vốn đã đọc: bản ghi release đã pin cho lượt và `active_since` trong cùng lần đọc registry
    (`releases.published_at()`). Không thêm câu SQL, không thêm quyền.
  - Registry cũ chưa có giờ công bố: thẻ ghi "chưa ghi", trang vẫn chạy. Chế độ cũ: "Không áp dụng".
- **Tương thích hai chiều.** Pipeline có thể ghi payload mới lên cloud trước khi PM kịp Reboot bản public.
  - Code app cũ (`dwh/releases.py` và `_release_scope` của `dwh/guarded.py` ở commit `e7c17aa`) đọc payload mới vẫn chạy, vì chỉ
    đọc `active` và `releases`.
  - Test: `apps/retail_app/tests/test_ban_phuc_vu.py`.
- **Độ tươi đo bằng tuổi của bản đang phục vụ**, không dùng dbt source freshness theo ngày dữ liệu.
  - Dữ liệu dừng ở 2022-12-31 theo thiết kế, nên freshness theo ngày dữ liệu luôn đỏ; không đưa vào quality gate.
  - Ngưỡng cảnh báo phải theo lịch chạy (D2). Lịch Airflow còn tắt, nên thẻ chỉ hiện tuổi, không tô đỏ.
  - Từ 2026-10-19 lịch bật (target databricks) nhưng dữ liệu tĩnh, nên run hằng ngày `bo_qua` và tuổi của bản cứ tăng; tuổi lớn
    không có nghĩa là lỗi. Thẻ vẫn chỉ hiện tuổi, không tô đỏ. Muốn cảnh báo thì phải đo theo lần chạy gần nhất (kể cả `bo_qua`),
    mà app không đọc được `run_history` (D1). Chưa làm.

## Hợp đồng dữ liệu bản gọn (A3, bước S4, 2026-10-19)

Trước S4, hợp đồng của mỗi nguồn chỉ gồm header và số dòng, cộng SHA-256 của file; snapshot lưu mọi cột dạng chuỗi.
- **Hợp đồng** (`scripts/ingest/source_contract.py`):
  - `SOURCES` giữ nguyên (header, số dòng), để `snapshot.validate` / `prepare` không đổi và `snapshot_id` không đổi.
  - Thêm `COLUMNS`: mỗi cột có (kiểu, được rỗng). Kiểu là đúng kiểu model staging cast (`cast({{ clean(col) }} as <kiểu>)`;
    `type_double()` = `double`); cột staging không cast là `string`. Chỉ ba cột được rỗng: `promotions.applicable_category`
    (rỗng = mọi ngành hàng), `order_items.promo_id`, `order_items.promo_id_2`.
  - Thêm `KEYS`: khóa chính của 13 nguồn. `order_items` không có khóa tự nhiên: 16 nhóm trùng `(order_id, product_id)` là dữ liệu
    đúng, staging không dedup và lấy thứ tự dòng theo `_src_row`.
  - Khóa ngoại không kiểm ở đây, dbt test lo như cũ.
- **Validator** (`scripts/pipeline/contract.py`):
  - Chạy ở stage `prepare`, trên parquet của snapshot (cả snapshot mới lẫn `--snapshot-id`), trước build.
  - Dùng DuckDB với đúng biểu thức của staging: giá trị khác rỗng sau `nullif(trim(x), '')` phải `try_cast` được sang kiểu khai báo;
    cột không được rỗng thì không có giá trị rỗng (chuỗi chỉ có khoảng trắng tính là rỗng, như staging); khóa chính không trùng.
- **Gặp dòng sai:**
  - Không bỏ dòng rồi chạy tiếp (bỏ dòng làm lệch đối soát G/COGS với `sales`, `CLAUDE.md` §5 điểm 1) và không sửa hay khử dòng
    (§5 điểm 8).
  - Ghi `runs/<run_id>/quarantine/<nguồn>.csv` (`_src_row`, lý do, cột, cả dòng gốc; tối đa 1.000 dòng mỗi lý do) và
    `quarantine/summary.json` (đếm đủ số dòng sai theo nguồn và lý do).
  - Rồi dừng: `ValueError` → exit 2, Airflow không retry. Run không có `context.json` nên `build` không chạy được; lịch sử ghi `loi`.
  - Header sai, số dòng sai hay số field sai thì dừng ngay ở bước đọc CSV như trước, và cũng ghi lý do vào `summary.json`.
- **Đối chiếu với dbt bằng test:** danh sách nguồn khớp `_sources.yml`; cột và kiểu khớp cast trong 14 model staging
  (`scripts/pipeline/tests/test_contract.py`).
- **Dữ liệu thật:** snapshot `5bd9a84aaf73` đạt hợp đồng, `snapshot_id` không đổi; riêng phần kiểm hợp đồng chạy 2,1 giây.
- `scripts/ingest` và `scripts/pipeline` nằm trong `code_version`: lần chạy sau S4 dựng bản mới.

## Nhật ký và lỗi

- `<root>/history.jsonl` (từ 2026-10-19): mỗi stage và mỗi lần rollback một dòng, kể cả lần lỗi; xem bằng lệnh `history`.
- `<root>/runs/<run_id>/quarantine/` (từ 2026-10-19, A3): dòng sai hợp đồng và `summary.json` của lần prepare lỗi.
- `<root>/runs/<run_id>/context.json`: nguồn, code, release, stage, kết quả đối soát.
- `<root>/runs/<run_id>/<target>/`: manifest, run_results, console và log dbt.
- `failure.json`: lần lỗi gần nhất, loại lỗi và stage; không chứa credentials. File này giữ bằng chứng lỗi dù retry sau đó thành công; đọc stage hiện tại trong context/Airflow.
- Airflow hiển thị task lỗi và log. Sai hợp đồng/quality gate trả exit 2, không retry; lỗi tạm thời retry hai lần cách hai phút. Chưa tích hợp gửi email/Slack.
- Trang Sức khỏe dữ liệu phản ánh bản đang phục vụ. Muốn xem lần pipeline mới bị lỗi, dùng Airflow và failure.json.
- `snapshot` là bất biến: file hỏng thì dừng; không ghi đè tự động để che hash mismatch.

## Kiểm chứng

Chạy kiểm thử bằng `.venv/Scripts/python.exe -m pytest scripts/pipeline/tests apps/retail_app/tests/test_releases.py`.
Bao gồm header/hash, multiline CSV, partial build, publish khi chưa đạt, CAS, retry, rollback, pin xuyên tool và cache tách release.
Kiểm app/cloud phải báo riêng: test giả lập guard không chứng minh quyền Databricks thực tế.

S2, tách dự báo thành stage riêng (2026-10-18; code + test đơn vị, một lần `run` local đạt; **chưa build image, chưa chạy DAG**):
- **Test mới** trong `scripts/pipeline/tests/test_pipeline.py`:
  - DAG đủ năm task đúng thứ tự, mỗi task gọi đúng stage CLI, timeout dự báo ≥ 2 × 956 giây, timeout subprocess dưới
    `execution_timeout` ở mọi task (kiểm AST, không cài Airflow);
  - `run` chạy năm stage;
  - retry `forecast` dùng lại kết quả đã có (đi qua đường dùng lại thật của `stage.run`, không train) và `build` không train lại;
  - `build` đòi `forecast` xong; `build` chặn kết quả dự báo bị sửa sau khi ghi;
  - run bị bỏ qua thì `forecast` cũng bỏ qua;
  - lỗi hợp đồng dừng ở `forecast`, giữ trạng thái `prepared`;
  - run prepare bằng code cũ báo tạo run_id mới.
- **Test cũ viết lại** (PM cho phép): `scripts/forecast/tests/test_forecast.py::test_build_runs_forecast_before_dbt` nay khẳng
  định `forecast` chạy xong trước, `build` chỉ kiểm rồi truyền `forecast_path` cho dbt, không gọi `forecast_stage`. Sửa file test
  không đổi `model_version` (chỉ băm `scripts/forecast/*.py`, không đệ quy): vẫn `3ac33fc83143`.
- **Kết quả:** `scripts/forecast/tests` + `scripts/pipeline/tests` + `test_releases.py` 46/46 đạt.
- **Docstring cũ:** đầu `scripts/forecast/stage.py` vẫn ghi "Chạy trong stage `build`". Cố ý không sửa, vì sửa file đó đổi
  `model_version`, kéo theo train lại.
- **Lần `run` local (2026-10-18):**
  - `s2-20261018-01` bị bỏ. Claude Code dừng tiến trình nền vì máy sắp hết RAM, giữa stage `forecast`. Run để lại `context.json`
    trạng thái `prepared` (bản ứng viên `134ee74c…`), không có kết quả dự báo, không publish. Không chạy tiếp được vì sau đó phiên
    B8 sửa `apps/` (`code_version` đã khóa lúc prepare); để nguyên, không xóa. Lần thử thứ hai trong Claude Code cũng bị dừng ngay
    ở `prepare`, không ghi gì.
  - `s2-20261018-02`: PM tự chạy `run` trong một cửa sổ PowerShell riêng, ngoài Claude Code, để tránh cơ chế dừng tác vụ nền khi
    thiếu RAM. Root `warehouse/pipeline`, target `duckdb`, bắt đầu 15:07:19 UTC.
  - Năm stage `prepared → forecasted → built → validated → published`, không có `failure.json`.
  - `code_version` `299b7d36e9af…` băm HEAD `a4abd41` **cộng code S2 chưa commit** (`scripts/pipeline/cli.py`, test). Bản cloud ở
    S6 phải dựng lại từ commit sạch.
  - Snapshot `5bd9a84aaf73`. Stage dự báo 157 giây, 32 lần fit (2 lần dùng phương án dự phòng), ứng viên chính `lgbm_full / direct`
    ở bước 2; có hai ConvergenceWarning của statsmodels như các lần trước.
  - dbt PASS=223, 0 lỗi; theo manifest có 220 node model/seed/test (56 / 3 / 161), đều đạt. Số này khác 222 của lần trước vì đã có
    phần dbt của B8. Có các test `assert_rpt_forecast`, `assert_rpt_forecast_actual`, `assert_rpt_gap_peak`.
  - Bản mới có `gap_g_minus_r` (`rpt_revenue_total`, `rpt_revenue_yearly`), `peak_month` / `trough_month`
    (`rpt_calendar_phase`, `rpt_calendar_stability`). `rpt_forecast_daily` / `_backtest` / `_actual` có 8.220 / 546 / 3.833 dòng.
  - Quality: 3.833 ngày khớp snapshot, 36 relation; `cloud_parity=false`.
  - Publish: active local đổi từ `fc14b8a2f5a24ff99a434d7c` sang **`06f157ee26ce43639051ad35`**; registry có 5 bản.
  - So dự báo bằng `so_sanh_du_bao.py` với `runs/dbx-20261017-01` (cùng `model_version` `3ac33fc83143`, cùng snapshot, Python 3.13.5):
    **lệch 0** ở mọi cột. 8.220 / 8.220 dòng ghép được; dự báo điểm, biên khoảng 80% và COGS của 15 ứng viên và mốc lệch 0;
    điểm backtest trùng; tổng tháng model chính lệch 0%. Không so với `b3b-01` (`model_version` `a78d5b07d43c`, trước bản sửa
    `holidays`).
  - Chưa chứng minh bằng lần chạy thật: "run đang dở thì chạy tiếp cùng run_id". Hai run trên không có cơ hội chạy tiếp; ca này
    mới có test đơn vị.
- **Chưa chạy:** build image và DAG Docker (S6).
- **Chạy cloud bằng runner một stage mỗi lần** (`warehouse/pipeline/chay_pipeline_dbx.py`): nay phải chạy `forecast` giữa `prepare`
  và `build`. Thứ tự bốn stage ở mục Databricks 2026-10-17 là lịch sử.

S3, giám sát A4 (2026-10-19; code + test, một chuỗi chạy local trong root riêng; **chưa chạy cloud**). Thiết kế ở mục "Giám sát" phía trên.
- **Test trong phiên** (test nhanh, luật 7):
  - `scripts/pipeline/tests` 32/32 (8 test mới):
    - lịch sử khi đạt, khi bỏ qua (run bỏ qua, stage đã xong), khi lỗi giữa chừng (`ConnectionError` ở build, không ghi nội dung lỗi);
    - rollback đạt và rollback mã sai;
    - lỗi ghi lịch sử không che lỗi gốc, không biến publish đã đổi con trỏ thành lỗi;
    - `active_since` cạnh con trỏ, không sửa bản ghi release;
    - lệnh `history` (mới nhất trước, bỏ dòng ghi dở);
    - target databricks ghi bảng writer, không grant cho reader.
  - `test_releases.py` + `test_ban_phuc_vu.py` (mới) 17/17:
    - giờ công bố đọc cùng lần pin;
    - code app CŨ ở `e7c17aa` đọc payload MỚI (DuckDB `resolve`, `allowed_versions`; guard cũ `_release_scope` ở chế độ versioned và
      chế độ cũ);
    - AppTest trang Sức khỏe ở chế độ cũ, ở versioned với registry mới, và ở versioned với registry cũ.
  - Test sẵn có của trang Sức khỏe trong `test_m5.py`, `test_smoke.py`, `test_m1.py` (DuckDB) 27/27.
- **Chuỗi chạy do PM tự chạy ngoài Claude Code** (luật 7), root `warehouse/pipeline-s3`, target duckdb, snapshot `5bd9a84aaf73`:
  - `code_version` `6549051594b0…` băm HEAD `e7c17aa` cộng code S3 chưa commit và thay đổi B8 chưa commit của phiên khác. Không dùng
    cho cloud.
  - Root riêng nên bản active local `06f157ee…` không đổi.
  - Run `s3-20261019-01` → release `7ba32a2fae03418c9a3453a6`, năm stage đạt, không có `failure.json`.
  - Chạy lại cùng run_id: năm dòng `bo_qua`, không train lại.
  - Run `s3-20261019-02 --force` → release `f8dba99c0c6042c1a985b3c9`, năm stage đạt.
  - Quality cả hai run: 3.833 ngày khớp snapshot, 36 relation.
  - Rollback `s3-rb-01` về `7ba32a2f…` ghi `dat`; lặp lại (`s3-rb-02`) ghi `bo_qua`, giờ công bố không đổi.
  - `state.json`: active `7ba32a2f…`, `active_since` = `{7ba32a2f…, 2026-10-19T01:29:32Z}`; hai bản ghi release không có trường mới.
  - Rollback mã không có (`s3-rb-sai`, `--release-id 000000000000000000000000`):
    - CLI báo "không có phiên bản … trong registry; các bản rollback được: 7ba32a2f…, f8dba99c…", exit 2;
    - lịch sử ghi `loi`, `error_type` `SystemExit`;
    - active và `active_since` không đổi.
  - `history.jsonl` 18 dòng, đủ năm stage của mỗi run, các dòng `bo_qua` và ba dòng rollback (`dat`, `bo_qua`, `loi`); lệnh `history`
    in đúng các dòng này.
- **Thời gian stage dự báo:**
  - Run 1: 6,3 phút theo đồng hồ (`forecast_meta`: 350 giây train).
  - Run 2: **19,6 phút** theo đồng hồ, trong khi `forecast_meta` ghi 301 giây. Khoảng chênh khoảng 15 phút nằm ngoài phần train
    `stage.run` tự đo; **chưa rõ nguyên nhân** (máy thiếu RAM là giả thuyết, chưa kiểm).
  - Vẫn dưới `execution_timeout` 45 phút của task Airflow, nhưng sát hơn lần đo 956 giây trước đây.
- **Giới hạn:** lệnh gõ sai cú pháp (argparse báo lỗi, ví dụ thiếu giá trị `--release-id`) dừng trước khi vào `execute` hay khối rollback,
  nên **không có dòng lịch sử**. Mã bản sai nhưng đúng cú pháp thì có dòng `loi`.

S4, hợp đồng dữ liệu A3 (2026-10-19; code + test, một chuỗi chạy local trong root riêng; **chưa chạy cloud**). Thiết kế ở mục
"Hợp đồng dữ liệu bản gọn" phía trên.
- **Test trong phiên:**
  - `scripts/pipeline/tests/test_contract.py` (mới) 24/24:
    - đối chiếu: nguồn khớp `_sources.yml`; cột, thứ tự và kiểu khớp cast ở 14 model staging;
    - snapshot thật đạt, `snapshot_id` vẫn `5bd9a84aaf73`;
    - đột biến (CSV tạm, hợp đồng tạm): sai kiểu integer, ngày không có thật, rỗng ở cột không được rỗng, chuỗi chỉ có khoảng trắng,
      khóa trùng, đổi tên cột;
    - mỗi ca dừng ở `prepare` (`ValueError` → exit 2), có `quarantine/summary.json` và CSV dòng sai đủ `_src_row`, lý do, cả dòng
      gốc; lịch sử ghi `prepare` / `loi`; không có `context.json`, `build` không chạy; registry không đổi;
    - `--snapshot-id` cũng đi qua hợp đồng.
  - `scripts/pipeline/tests` + `scripts/forecast/tests` + `test_releases.py` + `test_ban_phuc_vu.py` 85/85.
- **Chuỗi chạy do PM tự chạy ngoài Claude Code** (luật 7), root `warehouse/pipeline-s4`, target duckdb:
  - `code_version` `5c27dddee29b…` = HEAD `9f037dd` cộng code S4 chưa commit. Không dùng cho cloud.
  - Run `s4-20261019-01`: năm stage đạt, publish `e9e6f92f221942c2bcfcbbcf`; không có thư mục `quarantine`, không có `failure.json`.
    Quality 3.833 ngày khớp snapshot, 36 relation. Dự báo 372 giây theo đồng hồ, khớp 369 giây trong `forecast_meta`.
  - `prepare --snapshot-id 5bd9a84aaf73` (`s4-20261019-02`): snapshot cũ đạt hợp đồng; run bị bỏ qua (cùng snapshot, cùng code với
    bản đang phục vụ), lịch sử ghi `bo_qua`. Không có thư mục `quarantine`.
- **Thời gian stage `prepare`** (từ `history.jsonl`):

  | Lần chạy | Validator | Thời gian |
  |---|---|---|
  | `s3-20261019-01` (đọc 14 CSV, ghi snapshot) | chưa có | 15 giây |
  | `s3-20261019-02` (đọc 14 CSV, ghi snapshot) | chưa có | 13 giây |
  | `s4-20261019-01` (đọc 14 CSV, ghi snapshot, kiểm hợp đồng) | có | 21 giây |
  | `s4-20261019-02` (`--snapshot-id`, chỉ kiểm snapshot có sẵn) | có | 3 giây |

  Phần kiểm hợp đồng đo riêng trên snapshot thật chạy 2,1 giây; phần còn lại của khoảng chênh 6–8 giây là dao động của máy.
- **Mẩu sót:** `warehouse/pipeline/snapshots/prepare-iracv4u4` là thư mục tạm của lần chạy S2 bị dừng vì thiếu RAM (2026-10-18). Vô
  hại (không phải snapshot, `--snapshot-id` chỉ nhận mã 12 ký tự hex); để nguyên, không xóa.

Nghiệm thu local ngày 2026-10-11/12:
- CLI Windows `acceptance-02`: dbt 217/217 đạt; 3.833 ngày G/COGS khớp tuyệt đối với snapshot `5bd9a84aaf73`;
  33 relation nghiệp vụ được ghi nhận trong candidate. `cloud_parity=false` vì không chạy cloud.
- DAG Airflow `acceptance-docker-01`: cả bốn task thành công; dbt trong container đạt 217/217.
  App trên Windows đọc được `rpt_build_info` và `rpt_revenue_total` từ artifact do Docker tạo.
- Đã đổi con trỏ local từ release `0f7e8347c38441f2b56146df` sang `6f8654fb4b4348c483a78b64`,
  rollback về bản cũ rồi trở lại bản mới. Retry rollback cùng bản không đổi dữ liệu.
- Bộ kiểm thử pipeline/release: 14/14 đạt; hồi quy app/AI chọn lọc: 173 đạt, 109 bỏ qua vì cần cloud,
  25 không chọn vì PostgreSQL. AppTest bảy trang đạt trên bản DuckDB có version.
- Những con số trên chứng minh đường local. Chưa nghiệm thu quyền, parity hoặc rollback thật trên Databricks;
  chưa chạy LLM thật trong đợt automation.

Nguồn tham khảo: [Airflow best practices](https://airflow.apache.org/docs/apache-airflow/stable/best-practices.html),
[OAuth M2M Databricks](https://docs.databricks.com/aws/en/dev-tools/auth/oauth-m2m).
