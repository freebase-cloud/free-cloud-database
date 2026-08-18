# Examples

Two of the six scenarios from the main README, turned into code you can run.

Both need a free PostgreSQL instance from [freebase.cloud](https://freebase.cloud) — one uses the
5432 wire protocol, the other uses the MCP endpoint, which is a useful contrast in itself.

## ci_fixture.sh — the schema-per-run pattern

Creates a schema named after the CI run, applies a small feature-flag schema inside it, seeds it,
asserts a handful of things, and drops the schema on the way out. The teardown is on an `EXIT` trap,
so it runs whether the assertions passed, failed, or you hit Ctrl-C.

```bash
export FREEBASE_PG_DSN="postgresql://freebase@HOST:5432/mydb"
chmod +x ci_fixture.sh
./ci_fixture.sh
```

Output on a healthy run:

```
--> creating schema ci_local_41233_1755500000
--> applying migrations
--> seeding
--> assertions
    ok   flags seeded                               = 3
    ok   prod has no overrides yet                  = 0
    ok   dark_mode effective in staging             = t
    ok   audit rows for new_checkout                = 1
    ok   invalid environment rejected

all assertions passed

--> dropping schema ci_local_41233_1755500000
```

In GitHub Actions, pass the run id so parallel jobs cannot collide:

```yaml
- run: ./examples/ci_fixture.sh
  env:
    FREEBASE_PG_DSN: ${{ secrets.FREEBASE_PG_DSN }}
    CI_RUN_ID: ${{ github.run_id }}-${{ github.run_attempt }}
```

Replace the assertion block with your real test command. The fixture around it is the part worth
copying — schema isolation is cheaper than database isolation and the teardown is one statement.

Requires `psql` (`postgresql-client`). Nothing else.

## agent_recall.py — memory that outlives the context window

A complete store-and-retrieve loop over MCP: create a table, attach a description to it, write
facts, read them back by topic.

```bash
export FREEBASE_MCP_URL="https://freebase.cloud/api/mcp/YOUR_TOKEN"
export FREEBASE_CONN="scratch"        # whatever you named the connection

python3 agent_recall.py setup
python3 agent_recall.py remember "deploys on Thursdays, never Fridays" \
    --topic release-process --source conv-8812
python3 agent_recall.py remember "uses pnpm, not npm" \
    --topic tooling --confidence 0.8
python3 agent_recall.py recall release-process
python3 agent_recall.py dump
```

`FREEBASE_CONN` has to match the connection name you chose when creating the session, because that
name prefixes every tool: a connection called `scratch` exposes `scratch_query`, `scratch_store`,
`scratch_list_tables` and `scratch_annotate_table`. Get it wrong and you will see a "tool not found"
error rather than anything more helpful. `python3 agent_recall.py tables` is the quickest way to
confirm.

The `setup` step does two things, and the second is the interesting one. `annotate_table` attaches a
paragraph explaining what the table means — that a `claim` is one self-contained third-person
statement, that `confidence` below 1.0 means inferred rather than stated. A model that reads that
description writes correct queries against the table on the first attempt. A model that reads
`topic, claim, source, confidence` writes something plausible and wrong.

Standard library only, Python 3.8+. The MCP client inside is about sixty lines and handles both
JSON and SSE-framed responses, which is what "Streamable HTTP" means in practice.

### On the SQL construction

`literal()` quotes values by doubling embedded apostrophes, which is correct for PostgreSQL string
literals and is what keeps this file dependency-free. In an application, use parameterised queries
through a real driver instead — this is a demonstration script, and the fact that it has to build
SQL as text is a limitation of doing everything over a single generic tool call, not a pattern to
copy into a service.
