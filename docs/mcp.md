# The meetings MCP server

`pipeline/meetings_mcp.py` is a read-only [MCP](https://modelcontextprotocol.io) server over the
meetings the towns' sites publish. An AI assistant connected to it can answer questions such as "what's
on Gloucester's agendas this week", "what has the Planning Board decided about short-term rentals", or
"which towns in Massachusetts voted on a PFAS settlement", with links to the meetings' pages and the
towns' own documents.

It reads only what each site already publishes ([Open data](site.md#open-data)):
`/data/meetings.json` and `/meetings/data/decisions.csv`. It makes no model calls and keeps nothing
about the questions it is asked. The towns come from the network's sitemap index
(`https://publick.org/sitemap.xml`), so a town is covered from its first build.

## Tools

| Tool | Answers |
|---|---|
| `list_towns(state?)` | The towns covered, each with its site and its meetings data |
| `upcoming_meetings(town, days?)` | A town's meetings from today through the next 14 days (up to 90): board, time, place, remote link, agenda |
| `search_meetings(town, text?, board?, date_from?, date_to?)` | A town's meetings, newest first, by words in the summaries and decisions, board, and dates |
| `get_meeting(town, meeting)` | One meeting whole: agenda and minutes, each with the town's document, the saved copy, and its summary and decisions |
| `search_decisions(text, town?, state?, kind?, date_from?, date_to?)` | Decisions containing the words, in one town, one state, or every town |

Every tool is marked read-only. Each answer carries the meeting's page, the town's document (the
record) and Publick's saved copy; each summary is labeled as written by a language model, and the
server's instructions ask the client to quote and cite the record.

## Scope

A server answers about every town, one state's towns, or one town. Asked about a town outside its scope,
a tool answers with an error that says what it covers.

```
python -m pipeline.meetings_mcp                       # every town
python -m pipeline.meetings_mcp --state ma            # Massachusetts's towns
python -m pipeline.meetings_mcp --town gloucester-ma  # Gloucester alone
```

Served over HTTP, the scope comes from the request's address (`meetings_query.scope_for_request`):

| Address | Scope |
|---|---|
| `publick.org/mcp` | every town |
| `publick.org/mcp/ma` | the towns in Massachusetts |
| `publick.org/mcp/gloucester-ma` or `gloucester-ma.publick.org/mcp` | Gloucester |

## Running it

Install its packages, then add it to a client:

```
pip install --require-hashes -r requirements-mcp.txt
```

Claude Code, for one state:

```
claude mcp add publick-ma -- python -m pipeline.meetings_mcp --state ma
```

Claude Desktop (`claude_desktop_config.json`), from the engine's folder:

```json
{
  "mcpServers": {
    "publick": {
      "command": "/path/to/python",
      "args": ["-m", "pipeline.meetings_mcp", "--town", "gloucester-ma"],
      "cwd": "/path/to/publick-engine"
    }
  }
}
```

Over Streamable HTTP, on this machine: `python -m pipeline.meetings_mcp --http --port 8000` serves
`http://127.0.0.1:8000/mcp` (stateless, JSON answers). Try it with the MCP Inspector:
`npx @modelcontextprotocol/inspector --cli http://127.0.0.1:8000/mcp --transport http --method tools/list`.

## How it reads

`pipeline/meetings_query.py` answers the questions over a `Reader`, which gives the town list and a
town's file. `SiteReader` reads the live sites over HTTPS and keeps each file for ten minutes. Another
reader (the sites' bucket, for one) needs only the same two methods, `towns()` and `read()`.

A search of decisions reads each town's `decisions.csv` in its scope, eight at a time; a town with a
year of minutes has about 200 KB. A search over more than `MAX_TOWNS_PER_SEARCH` towns (100) is refused
with a request to name a state or a town. A reader with one index of every town's decisions can answer
any scope instead, by giving its own `decisions_for()`.

The server reads export format `publick-meetings` version 1 (`EXPORT_VERSIONS`). When the export's
version moves up, add it there once the queries read it.

## Tests

`tests/test_meetings_query.py` runs every tool against made-up towns' files, with each scope, and the
server through the MCP SDK's in-process client.
