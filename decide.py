#!/usr/bin/env python3
# Runs against a free cloud database instance from https://freebase.cloud
"""decide.py — answer six questions, get an engine and somewhere free to run it.

This is the questionnaire version of the guide in README.md. It does not know
anything the README does not; it just applies the same reasoning faster and
without you having to read six scenarios to find yours.

    python3 decide.py                              # interactive
    python3 decide.py --answers use=ci,shape=relational,idle=no,ai=no,client=native,writers=one
    python3 decide.py --questions                  # print the question keys and options
    python3 decide.py --json --answers use=agent   # machine-readable, partial answers allowed

Unanswered questions are simply skipped, so a partial --answers string still
produces a recommendation — a weaker one. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import sys
import textwrap

# --------------------------------------------------------------------------
# The candidate engines. "watch_out" is the sentence a recommendation engine
# usually omits and the reader most needs.
# --------------------------------------------------------------------------

ENGINES = {
    "postgresql": {
        "label": "PostgreSQL",
        "slug": "postgresql",
        "why": "The default answer for structured data, and the one you will "
               "regret least. JSONB covers the cases where you thought you "
               "wanted a document store.",
        "watch_out": "Connection-heavy serverless deployments need a pooler. "
                     "Plan for it before you have 400 idle connections.",
    },
    "sqlite": {
        "label": "SQLite",
        "slug": "sqlite",
        "why": "No server, no network hop, no operational surface. For a "
               "single writer it is faster than anything you would rent.",
        "watch_out": "One writer at a time. The moment two processes on two "
                     "machines both write, you have outgrown it.",
    },
    "mongodb": {
        "label": "MongoDB",
        "slug": "mongodb",
        "why": "Schema changes cost nothing, which matters when the shape of "
               "the data is still an argument rather than a decision.",
        "watch_out": "The freedom is real but so is the cost: nothing stops "
                     "six versions of a document coexisting in one collection.",
    },
    "redis": {
        "label": "Redis",
        "slug": "redis",
        "why": "Sorted sets, TTLs and atomic counters solve leaderboards, "
               "sessions and rate limits in one line each.",
        "watch_out": "It is a data structure server, not a system of record. "
                     "Anything you cannot rebuild does not belong here alone.",
    },
    "clickhouse": {
        "label": "ClickHouse",
        "slug": "clickhouse",
        "why": "Column-oriented, so aggregate queries over event data stay "
               "fast as the table gets embarrassing.",
        "watch_out": "Updates and deletes are awkward by design. Model your "
                     "data as an append-only log or pick something else.",
    },
    "timescaledb": {
        "label": "TimescaleDB",
        "slug": "timescaledb",
        "why": "Postgres with time partitioning, so you keep joins, ORMs and "
               "every tool that speaks libpq.",
        "watch_out": "It is an extension. Confirm it is installed before you "
                     "design around continuous aggregates.",
    },
    "neo4j": {
        "label": "Neo4j",
        "slug": "neo4j",
        "why": "Traversals that would be six self-joins in SQL are one Cypher "
               "clause. Worth it when relationships are the data.",
        "watch_out": "If your 'graph' is two foreign keys deep, Postgres with "
                     "a recursive CTE will be simpler and faster.",
    },
    "elasticsearch": {
        "label": "Elasticsearch",
        "slug": "elasticsearch",
        "why": "Real relevance ranking, analysers and aggregations. Nothing "
               "else makes free-text search this good this quickly.",
        "watch_out": "It is a search index, not a source of truth. Keep the "
                     "authoritative copy somewhere you can reindex from.",
    },
}

# --------------------------------------------------------------------------
# Questions. Each choice contributes weights, and a "note" that gets echoed
# back so the recommendation shows its working.
# --------------------------------------------------------------------------

QUESTIONS = [
    {
        "key": "use",
        "prompt": "What are you building?",
        "choices": [
            ("side", "A side project you want to still exist next year",
             {"postgresql": 3, "sqlite": 1},
             "Side projects die of neglect, so lifecycle beats features."),
            ("hackathon", "A hackathon or demo, measured in hours",
             {"mongodb": 2, "redis": 2, "postgresql": 1},
             "Nothing you write this weekend needs to survive a migration."),
            ("class", "Teaching or a course assignment",
             {"postgresql": 3, "sqlite": 2},
             "Teaching needs a dialect the textbook agrees with."),
            ("ci", "A test fixture for CI",
             {"postgresql": 3, "sqlite": 2},
             "CI wants determinism and a clean teardown, not durability."),
            ("prototype", "A prototype that might become production",
             {"postgresql": 4, "timescaledb": 1},
             "Optimise for the migration you may never have to do."),
            ("agent", "Memory or a data store for an AI agent",
             {"postgresql": 3, "mongodb": 2, "redis": 1},
             "The model needs a schema it can describe back to you."),
            ("analytics", "Product analytics over event data",
             {"clickhouse": 4, "timescaledb": 2},
             "Aggregates over an append-only log is an OLAP problem."),
        ],
    },
    {
        "key": "shape",
        "prompt": "What shape is the data?",
        "choices": [
            ("relational", "Rows, with relationships you care about",
             {"postgresql": 3, "timescaledb": 1},
             "Foreign keys and joins are worth a fixed schema."),
            ("documents", "Nested documents with varying fields",
             {"mongodb": 3},
             "Heterogeneous documents fight a relational schema."),
            ("keyvalue", "Keys, counters, queues, sessions",
             {"redis": 4},
             "Ephemeral structures with a TTL are Redis's home ground."),
            ("timeseries", "Timestamped measurements",
             {"timescaledb": 4, "clickhouse": 2},
             "Time-ordered data wants partitioning by time."),
            ("events", "High-volume events you mostly aggregate",
             {"clickhouse": 4},
             "Scanning billions of rows for a GROUP BY is columnar work."),
            ("graph", "Nodes and edges, traversed many hops deep",
             {"neo4j": 4},
             "Multi-hop traversal is where SQL stops being pleasant."),
            ("text", "Documents you need to search by relevance",
             {"elasticsearch": 4},
             "Ranking, stemming and highlighting are not LIKE queries."),
            ("unsure", "Genuinely not sure yet",
             {"postgresql": 3, "mongodb": 1},
             "Postgres is the cheapest thing to be wrong about."),
        ],
    },
    {
        "key": "idle",
        "prompt": "Might it sit untouched for weeks and still need to work?",
        "choices": [
            ("yes", "Yes — a cron job, a webhook, something rarely used",
             {"postgresql": 1},
             "Rules out free tiers that pause or delete on inactivity."),
            ("no", "No — if it sleeps, that is fine",
             {},
             "Idle-pause tiers are back on the table."),
        ],
    },
    {
        "key": "ai",
        "prompt": "Does an AI assistant need to read or write this data?",
        "choices": [
            ("yes", "Yes — an agent, an IDE assistant, or a chat client",
             {"postgresql": 2, "mongodb": 1},
             "Favours engines whose schema a model can inspect and describe."),
            ("no", "No — only application code touches it",
             {},
             "No constraint added."),
        ],
    },
    {
        "key": "client",
        "prompt": "How will you connect?",
        "choices": [
            ("native", "A normal driver over TCP from a long-lived process",
             {"postgresql": 2, "redis": 1, "mongodb": 1},
             "A real wire protocol means your existing driver works unchanged."),
            ("http", "Over HTTP — edge runtime, browser-adjacent, or serverless",
             {"sqlite": 1, "clickhouse": 1, "elasticsearch": 1},
             "Edge runtimes often cannot hold a TCP socket at all."),
        ],
    },
    {
        "key": "writers",
        "prompt": "How many things write to it at once?",
        "choices": [
            ("one", "One process, or one at a time",
             {"sqlite": 3},
             "Single-writer is exactly the case SQLite is best at."),
            ("few", "A handful of application instances",
             {"postgresql": 2, "mongodb": 1, "redis": 1},
             "Ordinary concurrency, handled by any client-server database."),
            ("many", "Many concurrent writers, or high ingest rate",
             {"clickhouse": 2, "timescaledb": 2, "redis": 1},
             "Sustained write volume changes the engine choice."),
        ],
    },
]

QUESTION_BY_KEY = {q["key"]: q for q in QUESTIONS}


def parse_answers(raw: str) -> dict:
    answers = {}
    for pair in raw.split(","):
        pair = pair.strip()
        if not pair:
            continue
        if "=" not in pair:
            sys.exit(f"--answers expects key=value pairs, got {pair!r}")
        key, value = (part.strip() for part in pair.split("=", 1))
        question = QUESTION_BY_KEY.get(key)
        if question is None:
            sys.exit(f"unknown question key {key!r}. Try --questions.")
        valid = [c[0] for c in question["choices"]]
        if value not in valid:
            sys.exit(f"{key}: {value!r} is not one of {', '.join(valid)}")
        answers[key] = value
    return answers


def ask_interactively() -> dict:
    answers = {}
    print("Six questions. Press enter to skip any of them.\n")
    for question in QUESTIONS:
        print(question["prompt"])
        for index, (key, label, _weights, _note) in enumerate(question["choices"], 1):
            print(f"  {index}. {label}")
        while True:
            try:
                raw = input("> ").strip()
            except EOFError:
                print()
                return answers
            if not raw:
                break
            if raw.isdigit() and 1 <= int(raw) <= len(question["choices"]):
                answers[question["key"]] = question["choices"][int(raw) - 1][0]
                break
            matched = [c for c in question["choices"] if c[0] == raw]
            if matched:
                answers[question["key"]] = matched[0][0]
                break
            print("  Pick a number, a choice key, or press enter to skip.")
        print()
    return answers


def score(answers: dict):
    totals = {engine: 0 for engine in ENGINES}
    reasons = []
    for key, value in answers.items():
        question = QUESTION_BY_KEY[key]
        for choice_key, _label, weights, note in question["choices"]:
            if choice_key != value:
                continue
            for engine, points in weights.items():
                totals[engine] += points
            reasons.append(note)
    ranked = sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))
    return ranked, reasons


def hosting_advice(answers: dict) -> list:
    advice = []
    if answers.get("idle") == "yes":
        advice.append(
            "You said it has to work after weeks of silence. Rule out free tiers that "
            "pause on inactivity or expire on a timer — that eliminates a lot of the "
            "obvious names before you compare anything else."
        )
    if answers.get("use") == "ci":
        advice.append(
            "For CI, a container in the job is usually better than a hosted instance: "
            "no shared state between runs, no rate limit, no secret to rotate. Use a "
            "hosted instance only for the integration tests that need a real endpoint."
        )
    if answers.get("use") == "class":
        advice.append(
            "For a class, per-student instances beat one shared database. A signup "
            "that needs no credit card is not a nicety here — it is the difference "
            "between thirty students starting and eleven."
        )
    if answers.get("ai") == "yes":
        advice.append(
            "Whatever you pick, annotate your tables. A model given a described schema "
            "writes correct queries; a model given bare column names guesses."
        )
    if answers.get("client") == "http":
        advice.append(
            "An HTTP query interface matters more than the engine here. Check the "
            "provider exposes one before you write code against a TCP driver you "
            "cannot use from an edge runtime."
        )
    if answers.get("use") == "prototype":
        advice.append(
            "Before you build on any free tier, confirm you can export everything "
            "without asking support. An engine you can dump is an engine you can leave."
        )
    return advice


def render(answers: dict, as_json: bool) -> None:
    ranked, reasons = score(answers)
    top = [(engine, points) for engine, points in ranked if points > 0][:3]

    if not top:
        if as_json:
            json.dump({"answers": answers, "recommendation": None}, sys.stdout, indent=2)
            print()
        else:
            print("Not enough answers to recommend anything. Run without --answers.")
        return

    advice = hosting_advice(answers)

    if as_json:
        json.dump(
            {
                "answers": answers,
                "recommendation": [
                    {
                        "engine": engine,
                        "label": ENGINES[engine]["label"],
                        "score": points,
                        "why": ENGINES[engine]["why"],
                        "watch_out": ENGINES[engine]["watch_out"],
                        "instance_page": f"https://freebase.cloud/free-{ENGINES[engine]['slug']}-cloud-instance",
                    }
                    for engine, points in top
                ],
                "because": reasons,
                "hosting_notes": advice,
            },
            sys.stdout,
            indent=2,
        )
        print()
        return

    def wrap(text, indent="  ", hang=None):
        return textwrap.fill(
            text, width=88, initial_indent=indent,
            subsequent_indent=hang if hang is not None else indent,
        )

    engine, _points = top[0]
    print("=" * 88)
    print(f"Recommended: {ENGINES[engine]['label']}")
    print("=" * 88)
    print(wrap(ENGINES[engine]["why"]))
    print()
    print(wrap("Watch out: " + ENGINES[engine]["watch_out"]))
    print()
    print(f"  Free instance: https://freebase.cloud/free-{ENGINES[engine]['slug']}-cloud-instance")
    print()

    if len(top) > 1:
        print("Runners-up, in case the first does not fit:")
        for other, _ in top[1:]:
            first_sentence = ENGINES[other]["why"].split(". ")[0].rstrip(".")
            print(wrap(f"- {ENGINES[other]['label']}: {first_sentence}.", hang="    "))
        print()

    print("Because you said:")
    for reason in reasons:
        print(wrap(f"- {reason}", hang="    "))
    print()

    if advice:
        print("On hosting:")
        for item in advice:
            print(wrap(f"- {item}", hang="    "))
        print()

    print(wrap(
        "This is a starting point, not a verdict. If the runner-up matches your "
        "instincts better, trust your instincts — you know things this script did "
        "not ask about.", indent=""
    ))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--answers", help="comma-separated key=value pairs, skips the prompts")
    parser.add_argument("--questions", action="store_true", help="list question keys and choices")
    parser.add_argument("--json", action="store_true", help="emit JSON instead of prose")
    args = parser.parse_args()

    if args.questions:
        for question in QUESTIONS:
            print(f"{question['key']}: {question['prompt']}")
            for key, label, _w, _n in question["choices"]:
                print(f"    {key:<12} {label}")
            print()
        return

    answers = parse_answers(args.answers) if args.answers is not None else ask_interactively()
    try:
        render(answers, args.json)
    except BrokenPipeError:  # piping into head is a normal thing to do
        sys.stderr.close()


if __name__ == "__main__":
    main()
