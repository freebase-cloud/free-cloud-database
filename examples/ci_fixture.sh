#!/usr/bin/env bash
# Part of the freebase.cloud examples — https://freebase.cloud
#
# ci_fixture.sh — an isolated PostgreSQL fixture for one CI run.
#
# The pattern: create a schema named after the run, put everything inside it,
# and drop it on the way out whether or not the tests passed. One shared
# database, any number of parallel jobs, no cleanup job to forget about.
#
#   export FREEBASE_PG_DSN="postgresql://freebase@HOST:5432/mydb"
#   ./ci_fixture.sh
#
# In GitHub Actions the run id is already unique, so:
#
#   - run: ./examples/ci_fixture.sh
#     env:
#       FREEBASE_PG_DSN: ${{ secrets.FREEBASE_PG_DSN }}
#       CI_RUN_ID: ${{ github.run_id }}-${{ github.run_attempt }}
#
# The worked example is a feature-flag service: flags, their per-environment
# overrides, and an append-only audit trail. Small enough to read, relational
# enough that the constraints are doing real work.

set -euo pipefail

: "${FREEBASE_PG_DSN:?set FREEBASE_PG_DSN to your PostgreSQL connection string}"

# A schema name has to be a valid identifier, so squash anything that is not.
RUN_ID="${CI_RUN_ID:-local_$$_$(date +%s)}"
SCHEMA="ci_$(printf '%s' "$RUN_ID" | tr -c 'a-zA-Z0-9' '_' | cut -c1-48)"

psql_run() { psql "$FREEBASE_PG_DSN" -v ON_ERROR_STOP=1 -q "$@"; }
psql_val() { psql "$FREEBASE_PG_DSN" -v ON_ERROR_STOP=1 -tAq "$@"; }

teardown() {
  local status=$?
  echo
  echo "--> dropping schema $SCHEMA"
  psql "$FREEBASE_PG_DSN" -q -c "DROP SCHEMA IF EXISTS $SCHEMA CASCADE;" >/dev/null 2>&1 || {
    echo "    WARNING: teardown failed. Drop it by hand:"
    echo "    psql \"\$FREEBASE_PG_DSN\" -c 'DROP SCHEMA $SCHEMA CASCADE;'"
  }
  exit "$status"
}
# Runs on success, on failure, and on Ctrl-C. This is the whole point.
trap teardown EXIT INT TERM

echo "--> creating schema $SCHEMA"
psql_run -c "CREATE SCHEMA $SCHEMA;"

echo "--> applying migrations"
psql_run <<SQL
SET search_path TO $SCHEMA;

CREATE TABLE flags (
  key           text PRIMARY KEY CHECK (key ~ '^[a-z0-9_.-]+\$'),
  description   text NOT NULL,
  default_on    boolean NOT NULL DEFAULT false,
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE flag_overrides (
  key           text NOT NULL REFERENCES flags(key) ON DELETE CASCADE,
  environment   text NOT NULL CHECK (environment IN ('dev', 'staging', 'prod')),
  enabled       boolean NOT NULL,
  rollout_pct   smallint NOT NULL DEFAULT 100 CHECK (rollout_pct BETWEEN 0 AND 100),
  PRIMARY KEY (key, environment)
);

CREATE TABLE flag_audit (
  id            bigserial PRIMARY KEY,
  key           text NOT NULL,
  environment   text,
  actor         text NOT NULL,
  action        text NOT NULL,
  at            timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX flag_audit_key_at ON flag_audit (key, at DESC);
SQL

echo "--> seeding"
psql_run <<SQL
SET search_path TO $SCHEMA;

INSERT INTO flags (key, description, default_on) VALUES
  ('new_checkout',   'Rewritten checkout flow',              false),
  ('dark_mode',      'User-selectable dark theme',           true),
  ('bulk_export',    'CSV export of the whole account',      false);

INSERT INTO flag_overrides (key, environment, enabled, rollout_pct) VALUES
  ('new_checkout', 'dev',     true,  100),
  ('new_checkout', 'staging', true,   50),
  ('bulk_export',  'dev',     true,  100);

INSERT INTO flag_audit (key, environment, actor, action) VALUES
  ('new_checkout', 'staging', 'deploy-bot', 'rollout:50'),
  ('bulk_export',  'dev',     'rmoore',     'enabled');
SQL

# ---------------------------------------------------------------------------
# The assertions. Replace with your real test command; the fixture around it
# is what this file is demonstrating.
# ---------------------------------------------------------------------------

failed=0
assert_eq() {
  local label="$1" expected="$2" actual="$3"
  if [ "$expected" = "$actual" ]; then
    printf '    ok   %-42s = %s\n' "$label" "$actual"
  else
    printf '    FAIL %-42s expected %s, got %s\n' "$label" "$expected" "$actual"
    failed=$((failed + 1))
  fi
}

echo "--> assertions"

assert_eq "flags seeded" "3" \
  "$(psql_val -c "SET search_path TO $SCHEMA; SELECT count(*) FROM flags;")"

assert_eq "prod has no overrides yet" "0" \
  "$(psql_val -c "SET search_path TO $SCHEMA; SELECT count(*) FROM flag_overrides WHERE environment='prod';")"

# Effective state for an environment: the override if there is one, else the default.
assert_eq "dark_mode effective in staging" "t" \
  "$(psql_val -c "
      SET search_path TO $SCHEMA;
      SELECT coalesce(o.enabled, f.default_on)
      FROM flags f
      LEFT JOIN flag_overrides o ON o.key = f.key AND o.environment = 'staging'
      WHERE f.key = 'dark_mode';")"

assert_eq "audit rows for new_checkout" "1" \
  "$(psql_val -c "SET search_path TO $SCHEMA; SELECT count(*) FROM flag_audit WHERE key='new_checkout';")"

# The CHECK constraint should reject an invalid environment.
if psql "$FREEBASE_PG_DSN" -v ON_ERROR_STOP=1 -q \
     -c "SET search_path TO $SCHEMA;
         INSERT INTO flag_overrides (key, environment, enabled) VALUES ('dark_mode','qa',true);" \
     >/dev/null 2>&1; then
  printf '    FAIL %-42s constraint did not fire\n' "invalid environment rejected"
  failed=$((failed + 1))
else
  printf '    ok   %-42s\n' "invalid environment rejected"
fi

echo
if [ "$failed" -gt 0 ]; then
  echo "$failed assertion(s) failed"
  exit 1
fi
echo "all assertions passed"
