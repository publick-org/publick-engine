#!/usr/bin/env python3
"""Run one of Publick's recipes in your own Claude account.

The recipe's instructions come from the Publick MCP server's prompt of the
same name, fetched on every run, so this script carries no recipe text and
picks up changes to the method without an update. Claude then answers by
calling the server's tools, with the server reached by the Anthropic API.

    python starter/recipes/run_recipe.py follow_matter --town gloucester-ma \
        --matter "Rogers Street seawall" --since 2026-12-01

Needs `pip install -r starter/recipes/requirements.txt` and an Anthropic credential
(ANTHROPIC_API_KEY, or a sign-in from `ant auth login`).
"""

import argparse
import json
import sys
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

DEFAULT_SERVER = "https://publick.org/mcp"
DEFAULT_MODEL = "claude-sonnet-5-5"
MCP_BETA = "mcp-client-2025-11-20"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
WEB_SEARCH_TOOL = "web_search_20260318"
MAX_TOKENS = 16000
# How many times a turn the server paused is sent back to go on.
MAX_RESUMES = 5

# Each recipe is a prompt on the server. The second item names the prompt
# arguments the recipe needs besides the town; the server validates them.
RECIPES = {
    "follow_matter": {"required": ("matter",), "optional": ("since",)},
    "board_prep": {"required": ("board",), "optional": ("meeting",)},
    "staff_memo": {"required": ("matter",), "optional": ()},
}


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Run a Publick recipe against the Publick MCP server.")
    parser.add_argument("recipe", choices=sorted(RECIPES))
    parser.add_argument("--town", required=True, help="town id, such as gloucester-ma")
    parser.add_argument("--matter", help="the matter to follow (follow_matter, staff_memo)")
    parser.add_argument("--board", help="the board to prepare for (board_prep)")
    parser.add_argument("--meeting", help="meeting date, YYYY-MM-DD (board_prep)")
    parser.add_argument("--since", help="YYYY-MM-DD, or a number of days back "
                        "(follow_matter; the server defaults to 7 days)")
    parser.add_argument("--web", action="store_true",
                        help="let Claude also search the web, beyond the town's record")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--server", default=DEFAULT_SERVER, help="MCP server URL")
    args = parser.parse_args(argv)
    spec = RECIPES[args.recipe]
    for name in spec["required"]:
        if not getattr(args, name):
            parser.error(f"{args.recipe} needs --{name}")
    for name in ("matter", "board", "meeting", "since"):
        if getattr(args, name) and name not in spec["required"] + spec["optional"]:
            parser.error(f"{args.recipe} takes no --{name}")
    if args.since and args.since.isdigit():
        args.since = (datetime.now(ZoneInfo("America/New_York")).date() - timedelta(days=int(args.since))).isoformat()
    return args


def prompt_arguments(args):
    """The arguments sent to the server's prompt, as strings."""
    values = {"town": args.town}
    for name in ("matter", "board", "meeting", "since"):
        if getattr(args, name):
            values[name] = getattr(args, name)
    if args.web:
        values["web"] = "yes"
    return values


def post_json(url, body):
    """POST a JSON-RPC request and return the reply's text and content type."""
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST",
        headers={"content-type": "application/json",
                 "accept": "application/json, text/event-stream"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read().decode(), response.headers.get("content-type", "")


def fetch_prompt(args, post=post_json):
    """The recipe's instructions: the server's prompt, filled in."""
    body = {"jsonrpc": "2.0", "id": 1, "method": "prompts/get",
            "params": {"name": args.recipe, "arguments": prompt_arguments(args)}}
    text, content_type = post(args.server, body)
    if content_type.startswith("text/event-stream"):
        text = next(line[5:] for line in text.splitlines() if line.startswith("data:"))
    reply = json.loads(text)
    if "error" in reply:
        raise SystemExit(f"The server refused the recipe: {reply['error'].get('message')}")
    return "\n\n".join(m["content"]["text"] for m in reply["result"]["messages"]
                        if m["content"].get("type", "text") == "text")


def build_request(prompt, args):
    """Keyword arguments for client.beta.messages.stream()."""
    tools = [{"type": "mcp_toolset", "mcp_server_name": "publick"}]
    if args.web:
        tools.append({"type": WEB_SEARCH_TOOL, "name": "web_search"})
    return {
        "model": args.model,
        "max_tokens": MAX_TOKENS,
        "betas": [MCP_BETA, FALLBACK_BETA],
        "fallbacks": "default",
        "mcp_servers": [{"type": "url", "url": args.server, "name": "publick"}],
        "tools": tools,
        "messages": [{"role": "user", "content": prompt}],
    }


def run(request, client=None):
    """Send the request and return Claude's answer as text.

    The server runs the MCP tool loop itself and may stop with
    stop_reason "pause_turn" before Claude has finished; the paused
    response is then sent back as the assistant's turn so Claude goes on
    from where it stopped, up to MAX_RESUMES times. When a response
    carries a container (the web search tool runs in one), later
    requests name it so the run keeps the same one.
    """
    import anthropic

    client = client or anthropic.Anthropic()
    messages = list(request["messages"])
    container = None
    parts = []
    for _ in range(MAX_RESUMES + 1):
        kwargs = dict(request, messages=messages)
        if container:
            kwargs["container"] = container
        try:
            with client.beta.messages.stream(**kwargs) as stream:
                message = stream.get_final_message()
        except anthropic.AuthenticationError:
            sys.exit("No valid Anthropic credential: set ANTHROPIC_API_KEY or run `ant auth login`.")
        except anthropic.RateLimitError:
            sys.exit("Rate limited by the Anthropic API; try again later.")
        except anthropic.APIConnectionError as error:
            sys.exit(f"Could not reach the Anthropic API: {error}")
        except anthropic.APIStatusError as error:
            sys.exit(f"The Anthropic API refused the request ({error.status_code}): {error.message}")
        if getattr(message, "container", None):
            container = message.container.id
        parts.extend(block.text for block in message.content if block.type == "text")
        if message.stop_reason != "pause_turn":
            break
        messages = messages + [{"role": "assistant", "content": message.content}]
    else:
        sys.exit(f"Claude had not finished after {MAX_RESUMES} resumed turns; try a narrower request.")
    if message.stop_reason == "refusal":
        sys.exit("Claude declined to answer.")
    if message.stop_reason == "max_tokens":
        print("(The answer was cut off at the token limit.)", file=sys.stderr)
    return "".join(parts)


def main(argv=None):
    args = parse_args(argv)
    print(run(build_request(fetch_prompt(args), args)))


if __name__ == "__main__":
    main()
