#!/usr/bin/env bash
# Lance PostgreSQL (port 5433) et Odoo 18 depuis les sources, sans Docker. À exécuter en root.
set -euo pipefail
work=${1:-/srv/erp-hub}; bin=$(ls -d /usr/lib/postgresql/*/bin | tail -1)
id postgres &>/dev/null || useradd -m postgres; id odoo &>/dev/null || useradd -m odoo
mkdir -p "$work/pg"; chown postgres "$work/pg"
if [ ! -f "$work/pg/PG_VERSION" ]; then
  su postgres -c "$bin/initdb -D $work/pg -A trust -U postgres" >/dev/null
fi
su postgres -c "$bin/pg_ctl -D $work/pg -o '-p 5433 -k /tmp' -l $work/pg/log -w start" >/dev/null
sql="psql -q -h localhost -p 5433 -U postgres"
$sql -c "create role odoo login createdb password 'odoo'" -c "create role hub login createdb password 'hub'" \
     -c "create database hub owner hub" 2>/dev/null || true
[ -d "$work/odoo" ] || git clone -q --depth 1 --branch 18.0 https://github.com/odoo/odoo "$work/odoo"
if [ ! -d "$work/venv" ]; then
  uv venv -q -p 3.12 "$work/venv"
  { grep -vE '^(python-ldap|psycopg2)' "$work/odoo/requirements.txt"; echo psycopg2-binary; echo phonenumbers; } \
    | uv pip install -q -p "$work/venv/bin/python" -r /dev/stdin setuptools
fi
odoo="$work/venv/bin/python $work/odoo/odoo-bin -d demo --db_host localhost --db_port 5433 -r odoo -w odoo"
$sql -lqt | grep -qw demo || su odoo -c "$odoo -i base --without-demo=all --stop-after-init --log-level=error"
su odoo -c "nohup $odoo --log-level=warn > /tmp/odoo.log 2>&1 &"
until curl -fs http://localhost:8069/web/health >/dev/null; do sleep 1; done
echo "Odoo prêt sur http://localhost:8069 ; tests : ODOO_URL=http://localhost:8069 pytest -q"
