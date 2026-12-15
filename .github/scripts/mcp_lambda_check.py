"""Checks the meetings MCP server's Lambda package (mcp_lambda.sh) as the function would run it: unpacked, with
nothing on the path but the package and Python's own library, it answers initialize and tools/list for the whole
network, which read no town's files. Run it on arm64 with Python 3.12, with -I -S:

    python -I -S .github/scripts/mcp_lambda_check.py dist/mcp-lambda.zip
"""

import json
import os
import sys
import tempfile
import zipfile


def main(package: str) -> None:
    with tempfile.TemporaryDirectory() as root:
        with zipfile.ZipFile(package) as z:
            z.extractall(root)
        sys.path.insert(0, root)
        os.environ.update(ORIGIN_SECRET="check", NETWORK="https://publick.org")
        from pipeline import meetings_lambda

        def ask(method, params, id):
            body = json.dumps({"jsonrpc": "2.0", "id": id, "method": method, "params": params})
            event = {"rawPath": "/mcp", "rawQueryString": "", "body": body, "isBase64Encoded": False,
                     "requestContext": {"http": {"method": "POST", "sourceIp": "192.0.2.1"}},
                     "headers": {"content-type": "application/json", "accept": "application/json, text/event-stream",
                                 "x-publick-host": "publick.org", "x-publick-origin-secret": "check"}}
            answer = meetings_lambda.handler(event, None)
            assert answer["statusCode"] == 200, answer
            return json.loads(answer["body"])["result"]

        info = ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                  "clientInfo": {"name": "check", "version": "1"}}, 1)
        assert info["serverInfo"]["name"] == "publick-meetings", info
        tools = sorted(t["name"] for t in ask("tools/list", {}, 2)["tools"])
        assert {"search_decisions", "search_documents", "archive_coverage"} <= set(tools), tools
        # boto3, which a search by state invokes its function with, is the runtime's own, not the package's: the
        # server starts without it, and with no function named never imports it.
        from pipeline import archive_query
        assert archive_query.StateSearch.from_env().function is None
        assert "boto3" not in sys.modules
        # A town's search file needs FTS5, with the tokenizer it's built with, in the runtime's own SQLite.
        from pipeline import document_search
        assert document_search.FTS5, "this Python's SQLite has no FTS5 with " + document_search.TOKENIZER
        # The state search functions, from the same package: a request is checked before any file is read.
        from pipeline import state_search_lambda
        answer = state_search_lambda.search({"state": "Massachusetts", "query": "budget"})
        assert answer.get("reason") == "request", answer
        import sqlite3
        print(f"The package answers, with {len(tools)} tools: {', '.join(tools)}; SQLite {sqlite3.sqlite_version} "
              "has FTS5")


if __name__ == "__main__":
    main(sys.argv[1])
