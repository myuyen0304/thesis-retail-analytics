FROM apache/airflow:3.3.2-python3.12
USER root
# lightgbm cần thư viện OpenMP của hệ thống (stage dự báo, 2026-10-15)
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
RUN python -m venv /opt/pipeline && chown -R airflow:0 /opt/pipeline
USER airflow
COPY deploy/airflow/requirements-pipeline.txt /tmp/requirements-pipeline.txt
RUN /opt/pipeline/bin/pip install --no-cache-dir -r /tmp/requirements-pipeline.txt
COPY --chown=airflow:0 scripts /opt/retail/scripts
COPY --chown=airflow:0 retail_dbt /opt/retail/retail_dbt
COPY --chown=airflow:0 apps/retail_app /opt/retail/apps/retail_app
COPY --chown=airflow:0 deploy/airflow/dags /opt/airflow/dags
# DAG sao_luu_hang_ngay cần pg_dump/psql (d2, 2026-12-17). Image gốc đã có postgresql-client của PGDG (bản 18 ở tag
# 3.3.2) nhưng không đặt vào PATH; trỏ /opt/pg-bin tới bản mới nhất, không tải thêm gói. pg_dump phải cùng hoặc mới hơn
# bản server (Neon, postgres:17 của metadata). Đặt cuối để không làm mất cache của lớp pip phía trên.
USER root
RUN ln -s "$(ls -d /usr/lib/postgresql/*/bin | sort -V | tail -n 1)" /opt/pg-bin && /opt/pg-bin/pg_dump --version
USER airflow
ENV PATH=/opt/pg-bin:${PATH}
WORKDIR /opt/retail
