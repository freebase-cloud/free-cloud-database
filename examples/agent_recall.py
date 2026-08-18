#!/usr/bin/env python3
# Needs a freebase.cloud account (free, no card): https://freebase.cloud
"""agent_recall.py — durable memory for an agent, over MCP, in standard-library Python.

Demonstrates the whole loop an agent needs: create the table, describe it so a
model stops guessing, write facts, and read them back with a real query rather
than by re-reading a transcript.

    export FREEBASE_MCP_URL="https://freebase.cloud/api/mcp/YOUR_TOKEN"
    export FREEBASE_CONN="scratch"          # the connection name you chose

    python3 agent_recall.py setup
    python3 agent_recall.py remember "prefers metric units" --topic units --source conv-8812
    python3 agent_recall.py recall units
    python3 agent_recall.py dump

Targets a PostgreSQL connection. The only thing engine-specific is the SQL, so
swapping the two statements at the bottom is enough to point it elsewhere.

No dependencies. Python 3.8+.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

ENDPOINT = os.environ.get("FREEBASE_MCP_URL")
CONNECTION = os.environ.get("FREEBASE_CONN", "scratch")

TABLE = "agent_recollections"


class McpError(RuntimeError):
    pass


class McpSession:
    """The smallest Streamable HTTP client that actually works.

    The token is a path segment of the endpoint URL, so there is no auth header
    to construct and nothing to leak into a log line beyond the URL itself.
    """

    def __init__(self, endpoint: str):
        self.endpoint = endpoint
        self.session_id = None
        self._next_id = 1
        self._initialize()

    def _post(self, payload: dict) -> str:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        request = urllib.request.Request(
            self.endpoint, data=json.dumps(payload).encode(), headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                returned = response.headers.get("Mcp-Session-Id")
                if returned:
                    self.session_id = returned
                return response.read().decode()
        except urllib.error.HTTPError as exc:
            raise McpError(f"HTTP {exc.code}: {exc.read().decode()[:400]}") from None

    @staticmethod
    def _decode(body: str):
        """A Streamable HTTP reply is JSON, or SSE frames wrapping JSON."""
        body = body.strip()
        if not body:
            return None
        if body.startswith("data:") or body.startswith("event:"):
            chunks = [
                line[5:].strip()
                for line in body.splitlines()
                if line.startswith("data:")
            ]
            body = "".join(chunks)
        message = json.loads(body)
        if "error" in message:
            error = message["error"]
            raise McpError(f"{error.get('code')}: {error.get('message')}")
        return message.get("result")

    def _initialize(self) -> None:
        self._decode(self._post({
            "jsonrpc": "2.0", "id": self._next_id, "method": "initialize",
            "params": {
                "protocolVersion": "2026-07-28",
                "capabilities": {},
                "clientInfo": {"name": "agent_recall", "version": "1.0.0"},
            },
        }))
        self._next_id += 1
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

    def call(self, tool: str, arguments: dict):
        result = self._decode(self._post({
            "jsonrpc": "2.0", "id": self._next_id, "method": "tools/call",
            "params": {"name": f"{CONNECTION}_{tool}", "arguments": arguments},
        }))
        self._next_id += 1
        return result

    @staticmethod
    def text_of(result) -> str:
        if not result:
            return ""
        blocks = result.get("content", []) if isinstance(result, dict) else []
        return "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()


# --------------------------------------------------------------------------
# The memory itself. One table, four columns that earn their place, and a
# description attached so a model reading the schema understands the intent.
# --------------------------------------------------------------------------

SCHEMA_SQL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
  id          bigserial PRIMARY KEY,
  topic       text NOT NULL,
  claim       text NOT NULL,
  source      text,
  confidence  real NOT NULL DEFAULT 1.0 CHECK (confidence BETWEEN 0 AND 1),
  recorded_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (topic, claim)
)
"""

DESCRIPTION = (
    "Long-term memory for an assistant. One row per durable fact. "
    "'topic' is a short slug used to retrieve related facts together. "
    "'claim' is a single self-contained statement written in the third person, "
    "never a question and never a whole conversation turn. "
    "'source' identifies where the fact came from (a conversation id, a URL). "
    "'confidence' is 1.0 for something the user stated directly and lower for "
    "anything inferred. Facts are unique on (topic, claim); re-stating one is a "
    "no-op rather than a duplicate."
)


def cmd_setup(session: McpSession) -> None:
    print(session.text_of(session.call("query", {"query": SCHEMA_SQL})) or "table ready")
    print(session.text_of(session.call("annotate_table", {
        "table": TABLE, "description": DESCRIPTION,
    })) or "description attached")
    print("\nAnnotating is the step people skip. A model reading bare column names")
    print("invents semantics; a model reading the sentence above does not.")


def cmd_remember(session: McpSession, claim: str, topic: str, source, confidence: float) -> None:
    statement = (
        f"INSERT INTO {TABLE} (topic, claim, source, confidence) "
        f"VALUES ({literal(topic)}, {literal(claim)}, {literal(source)}, {confidence}) "
        f"ON CONFLICT (topic, claim) DO UPDATE "
        f"SET source = EXCLUDED.source, confidence = EXCLUDED.confidence"
    )
    session.call("store", {"query": statement})
    print(f"remembered [{topic}] {claim}")


def cmd_recall(session: McpSession, topic: str, limit: int) -> None:
    query = (
        f"SELECT claim, source, confidence, recorded_at FROM {TABLE} "
        f"WHERE topic = {literal(topic)} "
        f"ORDER BY confidence DESC, recorded_at DESC LIMIT {int(limit)}"
    )
    output = session.text_of(session.call("query", {"query": query}))
    print(output or f"nothing recorded under topic {topic!r}")


def cmd_dump(session: McpSession) -> None:
    query = (
        f"SELECT topic, count(*) AS facts, max(recorded_at) AS latest "
        f"FROM {TABLE} GROUP BY topic ORDER BY facts DESC"
    )
    print(session.text_of(session.call("query", {"query": query})) or "(empty)")


def cmd_tables(session: McpSession) -> None:
    print(session.text_of(session.call("list_tables", {})) or "(no tables)")


def literal(value) -> str:
    """Single-quote a SQL string literal, doubling embedded quotes. NULL for None."""
    if value is None:
        return "NULL"
    return "'" + str(value).replace("'", "''") + "'"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("setup", help="create the table and attach its description")
    sub.add_parser("tables", help="list what the connection can see")
    sub.add_parser("dump", help="fact counts per topic")

    remember = sub.add_parser("remember", help="record one fact")
    remember.add_argument("claim")
    remember.add_argument("--topic", default="general")
    remember.add_argument("--source", default=None)
    remember.add_argument("--confidence", type=float, default=1.0)

    recall = sub.add_parser("recall", help="read facts back for a topic")
    recall.add_argument("topic")
    recall.add_argument("--limit", type=int, default=20)

    args = parser.parse_args()

    if not ENDPOINT:
        sys.exit("Set FREEBASE_MCP_URL to https://freebase.cloud/api/mcp/YOUR_TOKEN")

    try:
        session = McpSession(ENDPOINT)
        if args.command == "setup":
            cmd_setup(session)
        elif args.command == "tables":
            cmd_tables(session)
        elif args.command == "dump":
            cmd_dump(session)
        elif args.command == "remember":
            cmd_remember(session, args.claim, args.topic, args.source, args.confidence)
        elif args.command == "recall":
            cmd_recall(session, args.topic, args.limit)
    except McpError as exc:
        sys.exit(f"MCP call failed — {exc}")
    except urllib.error.URLError as exc:
        sys.exit(f"could not reach {ENDPOINT}: {exc.reason}")


if __name__ == "__main__":
    main()
