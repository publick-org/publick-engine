# Run a Publick recipe on your own Anthropic account

`run_recipe.py` runs one of the [Publick MCP server's](https://publick.org/mcp)
prompts (`follow_matter`, `board_prep`, `staff_memo`) through the Anthropic API
and prints the result. The prompt is fetched from the server on every run, so
the script holds no recipe text and follows the server's current method. Claude
reads the town's record by calling the server's tools, with the server reached
from the Anthropic API. Nothing here is part of a town's site or its build.

## Set up

Python 3.10 or later.

```
pip install -r starter/recipes/requirements.txt
```

Give it a credential, either way:

- `ant auth login` (a browser sign-in to a Claude Console account), or
- `export ANTHROPIC_API_KEY=...` with a key from the Console.

The runs draw on that account at API prices. Keep the key out of the repository.

## Run

```
python starter/recipes/run_recipe.py follow_matter \
    --town gloucester-ma --matter "Rogers Street seawall" --since 7
```

| Argument | Used by | Meaning |
|---|---|---|
| `recipe` | all | `follow_matter`, `board_prep` or `staff_memo` |
| `--town` | all | a town id from the server's `list_towns` |
| `--matter` | `follow_matter`, `staff_memo` | the matter, as the town's documents name it |
| `--board`, `--meeting` | `board_prep` | the board; optionally a meeting date, `YYYY-MM-DD` |
| `--since` | `follow_matter` | `YYYY-MM-DD`, or a number of days back (the server defaults to 7 days) |
| `--web` | all | also let Claude search the web, for what the town's record does not hold |
| `--model` | all | defaults to `claude-sonnet-5-5` |
| `--server` | all | defaults to `https://publick.org/mcp` |

The report goes to standard output; errors go to standard error with a non-zero
exit status. The `fallbacks` option on the request lets the API retry a refused
request on another model.

## Schedule it

Follow a matter every Monday at 7:00 and keep each week's report:

```
0 7 * * 1  cd /path/to/publick-engine && ANTHROPIC_API_KEY=... python starter/recipes/run_recipe.py follow_matter --town gloucester-ma --matter "Rogers Street seawall" --since 7 >> ~/reports/seawall.md 2>&1
```

Cron uses the machine's time zone. Set `--since` to the length of the interval,
so each run covers what is new since the last. Read the model's reports as an
index into the town's documents, which are the record: the report cites each
claim so it can be checked.

One run follows one matter in one town. To follow several, add a line for
each; a runner that loops over a list of towns is yours to write, and the server
tells each run which documents are new.

## Test

```
python -m pytest tests/test_starter_recipe.py
```

The tests check argument parsing and the request that is built, and need no
network or key.
