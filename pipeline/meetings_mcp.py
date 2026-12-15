"""A read-only MCP server over the towns' published meetings (pipeline/meetings_query.py).

It lets an AI assistant answer questions about the meetings of the towns Publick covers: what's coming
up, what a board has done on a subject, what was decided across a state. Every tool only reads what the
sites already publish, and every answer carries the meeting's page and the town's own document, which
is the record; summaries are labeled as a model's. Two tools read a town's document archive
(pipeline/archive_query.py): the agendas and minutes its listings link beyond what its site saved, with their
text as read from the PDF, from the town's files host; one of them searches a whole state's at once. One says what
the archive holds for each municipality in a state, from the public coverage files (pipeline/coverage_query.py).

A server answers about every town, one state's towns, or one town (meetings_query.Scope):

  python -m pipeline.meetings_mcp                      # every town, over stdio
  python -m pipeline.meetings_mcp --state ma           # Massachusetts's towns
  python -m pipeline.meetings_mcp --town gloucester-ma # Gloucester alone
  python -m pipeline.meetings_mcp --http --port 8000   # Streamable HTTP at http://127.0.0.1:8000/mcp

Its packages are in requirements-mcp.txt. docs/mcp.md says how to add it to a client.
"""

# No `from __future__ import annotations`: the tools' argument types carry descriptions made in build_server, for
# its scope, and the SDK reads them from the annotations, which it can't resolve from strings naming local values.
import argparse
from typing import Annotated, Any

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import Icon, ToolAnnotations
from pydantic import Field

from pipeline.archive_query import Archive
from pipeline.coverage_query import Coverage
from pipeline.meetings_query import (MAX_TOWNS_PER_SEARCH, NETWORK, Meetings, QueryError, Reader, Scope,
                                     SiteReader)


def read_only(title: str) -> ToolAnnotations:
    """A tool's annotations: read-only, and its title again, since some clients (a directory listing among them)
    read the title from the annotations rather than the tool's own."""
    return ToolAnnotations(title=title, readOnlyHint=True, destructiveHint=False, idempotentHint=True,
                           openWorldHint=False)


# A meeting's status, as upcoming_meetings, search_meetings and get_meeting give it (meetings_query._status()).
STATUS_HELP = ("status: scheduled; held, for a meeting today or earlier whose minutes or recording are posted; past, "
               "for one whose day has ended in the town with neither posted yet (which doesn't say it wasn't held); "
               "or cancelled, postponed or rescheduled, as the town lists it.")


INSTRUCTIONS = """\
Answers about the public meetings of {coverage}, from the agendas and minutes each town posts. \
{only}Each meeting has the town's own document (the record), Publick's saved copy, and a \
plain-language summary written by a language model and labeled as one, where a copy is saved (a document \
with no saved copy is labeled so, and has no summary); the town's document is the \
official record. A meeting marked removed_from_town_listing is one the town took off its own listing, \
so it may not take place. A meeting today or earlier is held where its minutes or a recording are posted; \
one whose day has ended with neither posted yet is past, which doesn't say it wasn't held. Towns are named \
as their sites name them (gloucester-ma, worcester-ma, bristol-ct); list_towns gives them, by state \
with state=ma. Dates are YYYY-MM-DD.

For what was decided (a vote, an approval, a settlement accepted, a contract awarded), start with \
search_decisions: it searches the decisions read from each meeting's minutes (or its agenda or \
recording until the minutes are summarized), {decisions_where}, and gives each with its meeting \
and the record it was read from. search_meetings searches the meetings' summaries, \
and search_documents the full text of the town's documents; they can miss a decision that search_decisions \
finds, so use them for what was discussed, or to read more around a decision.

These tools hold the official record only: what the town posted, with Publick's summaries of it, \
and nothing from other sources. A meeting's minutes are often posted weeks after it, so the record \
can be silent on what happened at a recent meeting. It also says little about why something \
matters, its history, or who supports or opposes it. Where the record doesn't answer a question, \
these tools have nothing more on it.

Summaries and decisions are an index, for finding things. The record is the town's own document: before \
quoting a figure, a date, a name or a vote, read it with get_document_text, and cite the record. \
search_documents searches the full text of every document Publick holds for a town{documents_state}: the \
agendas and minutes its site saved, past meetings' documents in its archive beyond them (with no summary), and its \
recordings' machine transcripts. Each agenda, minutes and recording that search_meetings and get_meeting \
give carries its id (document) for get_document_text, which gives its text a part at a time, as read from the PDF, not a summary, with links to \
the record and Publick's copy. Each says how its text was read: by text extraction; by OCR or a language \
model's reading of a scan, either of which can misread words and figures; or, for a recording, by speech to \
text: a machine transcript, which isn't the official record (the minutes are, once posted).

archive_coverage says what Publick's archive holds for {coverage_where}, and what it can't hold and why: \
a site that refuses Publick's reader, or no agendas or minutes posted online."""


# The most states the instructions name; past it they give how many, and list_towns gives the towns.
MAX_STATES_NAMED = 20


def coverage(reader: Reader, scope: Scope) -> tuple[str, int]:
    """The towns a server covers, as its instructions open with them: one town by its name, or Publick's towns
    with their states, from the network's own town list, so a state is named from its first town's site. If the
    list can't be read (or isn't there), the scope alone. With how many states it names."""
    if scope.town:
        return scope.describe(), 0
    try:
        states = sorted({t.state.upper() for t in reader.towns() if scope.allows(t.slug)})
    except (QueryError, OSError):
        states = []
    if not states:
        return f"the towns Publick covers ({scope.describe()})", 0
    if len(states) > MAX_STATES_NAMED:
        return f"the towns Publick covers in {len(states)} states", len(states)
    named = states[0] if len(states) == 1 else ", ".join(states[:-1]) + " and " + states[-1]
    return f"the towns Publick covers in {named}", len(states)


def only(scope: Scope, states: int) -> str:
    """The sentence after the opening: that the server covers its towns only, not their states' others."""
    if scope.town:
        return ""
    where = ("" if not (scope.state or states) else
             ", not every town in that state" if scope.state or states == 1 else ", not every town in those states")
    return (f"It covers those towns only{where}: list_towns says whether a town is covered, and a search by state "
            "covers only Publick's towns there. ")


def build_server(reader: Reader | None = None, scope: Scope = Scope(), network: str = NETWORK) -> MCPServer:
    """The server for a scope. Its instructions name the states its towns are in as the town list gives them when
    it's built: a server kept for a long time names a new state only once it's built again."""
    reader = reader or SiteReader(network)
    meetings = Meetings(reader, scope)
    covered, states = coverage(reader, scope)
    coverage_files = Coverage(meetings)
    archive = Archive(meetings, coverage=coverage_files)
    one_town = scope.town is not None
    town_help = (f"Always {scope.town}; may be left out." if one_town
                 else "The town, as its site names it: gloucester-ma.")

    # Each argument's description, which clients show beside it in the tool's input schema. The tools' own
    # descriptions say the same in prose, for clients that show only those.
    def about(description: str) -> Any:
        return Field(description=description)

    TownArg = Annotated[str | None, about(town_help + ("" if one_town else " list_towns gives them."))]
    DateFrom = Annotated[str | None, about("The earliest meeting date, YYYY-MM-DD, itself included.")]
    DateTo = Annotated[str | None, about("The latest meeting date, YYYY-MM-DD, itself included.")]

    server = MCPServer(name="publick-meetings", title="Publick: town meetings",
                       instructions=INSTRUCTIONS.format(
                           coverage=covered, only=only(scope, states),
                           decisions_where="in this town" if one_town
                           else "in one town or across Publick's towns in a state, a state at a time",
                           documents_state="" if one_town else ", or for every Publick town in a state at once",
                           coverage_where="this town" if one_town
                           else "every city and town in a state, including those these tools don't cover"),
                       website_url=network,
                       icons=[Icon(src=f"{network}/favicon.svg", mime_type="image/svg+xml", sizes=["any"]),
                              Icon(src=f"{network}/apple-touch-icon.png", mime_type="image/png",
                                   sizes=["180x180"])])

    async def answer(fn, *args, **kwargs) -> dict[str, Any]:
        try:
            # Abandoned, not waited for, when the request is cancelled (the hosted server's deadline): its reads
            # have timeouts of their own.
            return await anyio.to_thread.run_sync(lambda: fn(*args, **kwargs), abandon_on_cancel=True)
        except QueryError as error:
            raise ToolError(str(error)) from None

    @server.tool(title="List the towns covered", annotations=read_only("List the towns covered"),
                 description=f"The towns this server covers ({scope.describe()}), each with its site, "
                             "a page at a time (offset, limit up to 500; next_offset for the next page). "
                             "state: a two-letter code (ma) to list one state's towns. A town that isn't listed "
                             "isn't covered, and these tools have nothing on it.")
    async def list_towns(
            state: Annotated[str | None, about("A state's two-letter code, such as ma, to list only its towns.")] = None,
            offset: Annotated[int, about("How many towns to skip: the next_offset the page before gave. 0 if left "
                                         "out.")] = 0,
            limit: Annotated[int, about("How many towns to give, up to 500; 200 if left out.")] = 200,
    ) -> dict[str, Any]:
        return await answer(meetings.list_towns, state, offset, limit)

    @server.tool(title="Upcoming meetings", annotations=read_only("Upcoming meetings"),
                 description="A town's meetings from today through the next `days` days (1 to 90, "
                             "14 if left out): board, date, time, place, remote link, agenda. agenda is null "
                             "when the town hasn't posted one yet. agenda_start_time, where given, is the start "
                             "time the agenda's first page gives where it differs from the listing's start_time: "
                             f"check the agenda. {STATUS_HELP} {town_help}")
    async def upcoming_meetings(
            town: TownArg = None,
            days: Annotated[int, about("How many days ahead of today to look: 1 to 90, 14 if left out.")] = 14,
    ) -> dict[str, Any]:
        return await answer(meetings.upcoming, town, days)

    @server.tool(title="Search a town's meetings", annotations=read_only("Search a town's meetings"),
                 description="A town's meetings, newest first, narrowed by any of: all the words in text, "
                             "in the board's name or the summaries and decisions of its agenda, minutes or "
                             "recording (each meeting's matched names the fields they're in, such as "
                             "minutes.summary); all "
                             "the words in board, in the board's name or the meeting's title; dates "
                             "(date_from, date_to, YYYY-MM-DD). Without date_to (and with no date_from of today or later), "
                             "meetings after today with nothing posted yet are left out and counted "
                             "(later_scheduled): give date_to, or use "
                             "upcoming_meetings, for those. limit: up to 100, 20 if left out. "
                             f"{STATUS_HELP} {town_help}")
    async def search_meetings(
            town: TownArg = None,
            text: Annotated[str | None, about(
                "Words that must all be found, each as the start of a word, in the board's name, the meeting's "
                "title, or the summaries (headline, summary, decisions, items) of its agenda, minutes or "
                "recording, such as short-term rentals.")] = None,
            board: Annotated[str | None, about(
                "Words that must all be in the board's name or the meeting's title, such as planning.")] = None,
            date_from: DateFrom = None,
            date_to: Annotated[str | None, about(
                "The latest meeting date, YYYY-MM-DD, itself included. Without it (and with no date_from of today "
                "or later), meetings after today with nothing posted yet are left out and counted "
                "(later_scheduled).")] = None,
            limit: Annotated[int, about("How many meetings to give, up to 100; 20 if left out.")] = 20,
    ) -> dict[str, Any]:
        return await answer(meetings.search_meetings, town, text, board, date_from, date_to, limit)

    @server.tool(title="One meeting", annotations=read_only("One meeting"),
                 description="One meeting whole: its agenda and minutes (the town's document, Publick's "
                             "saved copy, and the summary with its decisions), its recording (the recording, its "
                             "length in seconds (all its parts), the machine transcript, and a language model's "
                             "summary of the "
                             "transcript with the decisions heard in it, each with its moment: the time in the "
                             "recording and a link to it there, where kept), every recording of the meeting "
                             "(recordings: address, title, length, part), place, changes since it was listed "
                             "(moved_from: the day it was first listed for), and corrections. meeting: its id or "
                             "page address, as the other tools give them. "
                             f"{STATUS_HELP} {town_help}")
    async def get_meeting(
            meeting: Annotated[str, about(
                "The meeting's id or its page address, as search_meetings, upcoming_meetings and "
                "search_decisions give them.")],
            town: TownArg = None,
    ) -> dict[str, Any]:
        return await answer(meetings.get_meeting, town, meeting)

    @server.tool(title="Search decisions", annotations=read_only("Search decisions"),
                 description="Decisions taken at meetings (votes, approvals, recommendations) that "
                             "contain all the words in text, newest first, each with its town, board, "
                             "meeting page and the record it was read from (minutes, agenda or recording), and "
                             "that document's id (document) for get_document_text, to read it before quoting where "
                             "the town's archive holds its text. "
                             "The place to look for what was decided. "
                             + ("" if one_town else "Narrow it to a town (town) or a state (state, ma). ")
                             + "kind: decided, recommended or procedural; dates as YYYY-MM-DD. "
                             "towns_searched counts the towns whose decisions were read.")
    async def search_decisions(
            text: Annotated[str, about(
                "Words that must all be found, each as the start of a word, in the decision or the board's name, "
                "such as short-term rentals.")],
            town: Annotated[str | None, about(
                town_help if one_town else
                "One town, as its site names it: gloucester-ma. Leave it out to search a state's towns (state).")]
            = None,
            state: Annotated[str | None, about(
                f"{scope.town}'s state's two-letter code; may be left out." if one_town else
                "A state's two-letter code, such as ma, to search the decisions of Publick's towns in it (not the "
                "state's other towns). A search of more than "
                f"{MAX_TOWNS_PER_SEARCH} towns at once may be refused: then name a town.")] = None,
            kind: Annotated[str | None, about(
                "decided, recommended or procedural; every kind if left out.")] = None,
            date_from: DateFrom = None,
            date_to: DateTo = None,
            limit: Annotated[int, about("How many decisions to give, up to 100; 25 if left out.")] = 25,
    ) -> dict[str, Any]:
        return await answer(meetings.search_decisions, text, town, state, kind, date_from, date_to, limit)

    @server.tool(title="Search a town's document archive", annotations=read_only("Search a town's document archive"),
                 description=("The full text of a town's documents: every agenda and minutes Publick holds for it "
                              "(those its site saved, and past meetings' documents in its archive beyond them) and its "
                              "recordings' machine transcripts. " if one_town else
                              "The full text of a town's documents, or of every Publick town's in a state at once "
                              "(state): every agenda and minutes Publick holds (those the town's site saved, and past "
                              "meetings' documents in its archive beyond them) and recordings' machine transcripts. ")
                             + "Narrowed by any of: all the words in text (each as the start of a word, though a word "
                             "of one or two letters is matched whole where a search file is read; \"a phrase\" in "
                             "quotes as it stands), the board (board), kind (agenda, minutes or transcript) and dates "
                             "(date_from, date_to, YYYY-MM-DD); newest first, or sort=\"best match\". limit: up to "
                             "100, 20 if left out. "
                             + ("Each has the town's address for it (record), Publick's copy, its meeting's page, how "
                                "its text was read (text extraction, OCR, a language model's reading of a scan, or "
                                "machine transcript), and with words, a snippet with them marked «like this». "
                                if one_town else
                                "Each has the town's address for it (record), how its text was read (text extraction, "
                                "OCR, a language model's reading of a scan, or machine transcript), and with words, a "
                                "snippet with them marked «like this»; a town's search also gives Publick's copy and "
                                "its meeting's page. A search by state needs words (text), gives each document's "
                                "town, and says so where it could search only part of the state (partial). ")
                             + f"get_document_text gives the whole text. {town_help}")
    async def search_documents(
            town: Annotated[str | None, about(
                town_help if one_town else
                "One town, as its site names it: gloucester-ma. Leave it out to search a state's towns (state).")]
            = None,
            text: Annotated[str | None, about(
                "Words that must all be in the document's text, each as the start of a word (one or two letters "
                "whole, where a search file is read); \"a phrase\" in quotes as it stands.")] = None,
            board: Annotated[str | None, about(
                "Words that must all be in the board's name or the meeting's title, such as planning.")] = None,
            kind: Annotated[str | None, about(
                "agenda, minutes or transcript. Left out, every kind where a search file is read; "
                "otherwise agendas and minutes, and its answer says so (full_text): ask for transcript to search "
                "those.")] = None,
            date_from: DateFrom = None,
            date_to: DateTo = None,
            limit: Annotated[int, about("How many documents to give, up to 100; 20 if left out.")] = 20,
            sort: Annotated[str | None, about(
                "newest (newest first, if left out) or best match (best match to text first, for a search by words "
                "where a search file is read; newest first otherwise).")] = None,
            state: Annotated[str | None, about(
                f"{scope.town}'s state's two-letter code; may be left out." if one_town else
                "A state's two-letter code, such as ma, to search the documents of every Publick town in it at once "
                "(not the state's other towns), by words (text).")] = None,
    ) -> dict[str, Any]:
        return await answer(archive.search, town, text, board, kind, date_from, date_to, limit, sort, state)

    @server.tool(title="What the archive holds", annotations=read_only("What the archive holds"),
                 description=(f"What Publick's document archive holds for {scope.town}, and what it can't hold "
                              "and why: " if one_town else
                              "What Publick's document archive holds for each city and town in a state, and what it "
                              "can't hold and why: every municipality in the state, not only those these tools "
                              "cover. With state alone (ma): the state's counts, the share of its residents whose "
                              "municipality's documents are held, and its municipalities a page at a "
                              "time (offset, limit up to 500; next_offset for the next page), each with its status, "
                              "and status to list one status only. With town (gloucester-ma, or a name with its "
                              "state: Gloucester, ma): ")
                             + "its sources (agendas or minutes, for the town's, the school's or a state portal's "
                             "boards), each with its status, the dates and counts of the documents held, and for a "
                             "blocked one, why and since when; and the boards whose documents are held. A status is "
                             "held, held_scanned (held, mostly scans), blocked (the site refuses Publick's reader), "
                             "not_online (no agendas or minutes posted online) or not_in_archive. as_of is the date "
                             "of Publick's coverage file the answer is from"
                             + ("." if one_town else "; town, the name these tools give a municipality they cover."))
    async def archive_coverage(
            state: Annotated[str | None, about(
                f"{scope.town}'s state's two-letter code; may be left out." if one_town else
                "A state's two-letter code, such as ma.")] = None,
            town: Annotated[str | None, about(
                town_help if one_town else
                "One municipality: as these tools name it (gloucester-ma), or by its name with state (Gloucester). "
                "Left out, the state's municipalities are listed.")] = None,
            status: Annotated[str | None, about(
                "held, held_scanned, blocked, not_online or not_in_archive, to list only the state's "
                "municipalities with that status.")] = None,
            offset: Annotated[int, about("How many municipalities to skip: the next_offset the page before gave. 0 if "
                                         "left out.")] = 0,
            limit: Annotated[int, about("How many municipalities to give, up to 500; 100 if left out.")] = 100,
    ) -> dict[str, Any]:
        return await answer(coverage_files.answer, town, state, status, offset, limit)

    @server.tool(title="One archived document's text", annotations=read_only("One archived document's text"),
                 description="The full text of one document: the town's own agenda or minutes as read from the "
                             "PDF (by text extraction, or for a scan by OCR or a language model's reading, which it "
                             "says), or a recording's machine transcript, which isn't the official record (the "
                             "minutes are, once posted). Not a summary. With the town's address for it (record) and "
                             "Publick's copy. document: its sha256, as search_documents, get_meeting and "
                             "search_meetings give it. A long text comes a part at a time "
                             f"(offset, max_chars up to 100000; next_offset for the next part). {town_help}")
    async def get_document_text(
            document: Annotated[str, about(
                "The document's id (its sha256), as search_documents, search_decisions, get_meeting and "
                "search_meetings give it.")],
            town: TownArg = None,
            offset: Annotated[int, about(
                "Where in the text to start, in characters: the next_offset the part before gave. 0 if left "
                "out.")] = 0,
            max_chars: Annotated[int, about("How many characters to give, 1000 to 100000; 30000 if left out.")] = 30000,
    ) -> dict[str, Any]:
        return await answer(archive.text, town, document, offset, max_chars)

    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--town", help="answer only about this town (gloucester-ma)")
    where.add_argument("--state", help="answer only about this state's towns (ma)")
    parser.add_argument("--network", default=NETWORK, help="the network's address (%(default)s)")
    parser.add_argument("--http", action="store_true", help="serve Streamable HTTP rather than stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    try:
        scope = Scope(town=args.town.strip().lower() if args.town is not None else None,
                      state=args.state.strip().lower() if args.state is not None else None)
    except QueryError as error:
        parser.error(str(error))
    server = build_server(scope=scope, network=args.network)
    if args.http:
        server.run("streamable-http", host=args.host, port=args.port, stateless_http=True, json_response=True)
    else:
        server.run("stdio")


if __name__ == "__main__":
    main()
