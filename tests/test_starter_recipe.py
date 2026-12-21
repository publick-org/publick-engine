"""The recipe runner in starter/: arguments and request building, with no network or key."""

import importlib.util
import json
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "run_recipe", Path(__file__).resolve().parent.parent / "starter" / "recipes" / "run_recipe.py")
run_recipe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(run_recipe)


def test_follow_matter_arguments():
    args = run_recipe.parse_args(
        ["follow_matter", "--town", "x-ma", "--matter", "A matter", "--since", "2026-12-01"])
    assert run_recipe.prompt_arguments(args) == {
        "town": "x-ma", "matter": "A matter", "since": "2026-12-01"}


def test_web_flag_sets_the_prompt_argument_and_adds_the_tool():
    args = run_recipe.parse_args(["board_prep", "--town", "x-ma", "--board", "Council", "--web"])
    assert run_recipe.prompt_arguments(args)["web"] == "yes"
    request = run_recipe.build_request("text", args)
    assert {"type": run_recipe.WEB_SEARCH_TOOL, "name": "web_search"} in request["tools"]


def test_request_uses_the_server_prompt_text_and_the_mcp_server():
    args = run_recipe.parse_args(["staff_memo", "--town", "x-ma", "--matter", "M"])
    request = run_recipe.build_request("the prompt", args)
    assert request["model"] == "claude-sonnet-5-5"
    assert request["messages"] == [{"role": "user", "content": "the prompt"}]
    assert request["mcp_servers"][0]["url"] == run_recipe.DEFAULT_SERVER
    assert request["tools"] == [{"type": "mcp_toolset", "mcp_server_name": "publick"}]


def test_since_in_days_becomes_a_date():
    args = run_recipe.parse_args(
        ["follow_matter", "--town", "x-ma", "--matter", "M", "--since", "14"])
    assert len(args.since) == 10 and args.since[4] == "-"


@pytest.mark.parametrize("argv", [
    ["follow_matter", "--town", "x-ma"],
    ["board_prep", "--town", "x-ma"],
    ["staff_memo", "--town", "x-ma", "--matter", "M", "--since", "7"],
    ["follow_matter", "--matter", "M"],
])
def test_missing_or_unsupported_arguments_are_refused(argv):
    with pytest.raises(SystemExit):
        run_recipe.parse_args(argv)


def test_fetch_prompt_asks_the_server_for_the_named_prompt():
    args = run_recipe.parse_args(["follow_matter", "--town", "x-ma", "--matter", "M"])
    sent = []

    def post(url, body):
        sent.append((url, body))
        reply = {"jsonrpc": "2.0", "id": 1, "result": {"messages": [
            {"role": "user", "content": {"type": "text", "text": "Report on it."}}]}}
        return json.dumps(reply), "application/json"

    assert run_recipe.fetch_prompt(args, post) == "Report on it."
    url, body = sent[0]
    assert url == run_recipe.DEFAULT_SERVER
    assert body["method"] == "prompts/get" and body["params"]["name"] == "follow_matter"


def test_a_server_error_stops_the_run():
    args = run_recipe.parse_args(["follow_matter", "--town", "x-ma", "--matter", "M"])
    post = lambda url, body: (json.dumps({"error": {"message": "no such town"}}), "application/json")  # noqa: E731
    with pytest.raises(SystemExit):
        run_recipe.fetch_prompt(args, post)


class _Block:
    def __init__(self, text):
        self.type = "text"
        self.text = text


class _Message:
    def __init__(self, text, stop_reason, container=None):
        self.content = [_Block(text)]
        self.stop_reason = stop_reason
        self.container = type("C", (), {"id": container})() if container else None


class _Client:
    """Stands in for anthropic.Anthropic(), answering with the given messages in turn."""

    def __init__(self, messages):
        self.answers = list(messages)
        self.requests = []
        client = self

        class _Stream:
            def __init__(self, kwargs):
                client.requests.append(kwargs)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def get_final_message(self):
                return client.answers.pop(0)

        self.beta = type("B", (), {"messages": type("M", (), {
            "stream": staticmethod(lambda **kwargs: _Stream(kwargs))})()})()


def test_a_paused_turn_is_sent_back_to_go_on():
    paused = _Message("Looking. ", "pause_turn", container="cntr_1")
    client = _Client([paused, _Message("Done.", "end_turn")])
    request = {"model": "m", "messages": [{"role": "user", "content": "the prompt"}]}
    assert run_recipe.run(request, client=client) == "Looking. Done."
    first, second = client.requests
    assert "container" not in first
    assert second["container"] == "cntr_1"
    assert second["messages"] == [
        {"role": "user", "content": "the prompt"},
        {"role": "assistant", "content": paused.content}]
    assert request["messages"] == [{"role": "user", "content": "the prompt"}]


def test_a_run_that_keeps_pausing_stops():
    client = _Client([_Message("", "pause_turn") for _ in range(run_recipe.MAX_RESUMES + 1)])
    with pytest.raises(SystemExit):
        run_recipe.run({"model": "m", "messages": []}, client=client)
    assert len(client.requests) == run_recipe.MAX_RESUMES + 1
