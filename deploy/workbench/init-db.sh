#!/bin/sh
set -eu
# New installations create one business database. Existing volumes are never dropped.
psql -v ON_ERROR_STOP=1 --username postgres --dbname postgres \
  --set=app_password="$XHS_APP_DB_PASSWORD" <<'SQL'
SELECT format('CREATE ROLE xhs_app LOGIN PASSWORD %L', :'app_password') \gexec
CREATE DATABASE xhs_workbench OWNER xhs_app;
SQL
