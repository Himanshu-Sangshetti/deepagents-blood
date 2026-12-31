# Text-to-SQL deep agent

A Blood port of upstream's [`examples/text-to-sql-agent`](https://github.com/langchain-ai/deepagents/tree/main/examples/text-to-sql-agent):
a deep agent that answers questions about the [Chinook](https://github.com/lerocha/chinook-database) sample database.
It has the agent's memory (`AGENTS.md`), two skills (`skills/`), the files in this folder and the four tools of
LangChain's `SQLDatabaseToolkit`.

## Run it

```sh
blood build text_to_sql_agent.main -o build/text-to-sql-agent      # in the repository root
cd examples/text-to-sql-agent
curl -L -o chinook.db https://github.com/lerocha/chinook-database/raw/master/ChinookDatabase/DataSources/Chinook_Sqlite.sqlite
cp .env.example .env                                               # then add your key
set -a; . ./.env; set +a
../../build/text-to-sql-agent "What are the top 5 best-selling artists?"
```

The answer is printed on standard output. A run calls a paid model unless `OPENAI_BASE_URL` names a free one.

| upstream | here |
|---|---|
| `agent.py` | `src/main.blood` |
| `SQLDatabaseToolkit` | `src/toolkit.blood` |
| `SQLDatabase` (SQLAlchemy) | `src/database.blood` |
| `AGENTS.md`, `skills/` | the same files |

## Differences from upstream

- The model is an OpenAI-compatible one (`MODEL`, default `gpt-4.1`, at temperature 0), where upstream uses Claude
  Sonnet 4.5: the SDK's program cannot yet run an agent on another provider.
- SQL runs on Blood's `bsqlite`, not on SQLite itself. The first line of a failed query's error is `bsqlite`'s, which
  does not name the missing table or column, and `WITH RECURSIVE`, `RIGHT` and `FULL` joins are not supported.
- `sql_db_schema` leaves out unique and check constraints, constraint names, `ON DELETE` and `ON UPDATE`, and generated
  columns. Chinook has none of these that upstream would show.
- A missing `chinook.db` is an error; SQLAlchemy would make an empty one.
- No panels, no LangSmith tracing, and `.env` is not read by the program.

`conformance/check_examples.py` runs this port and upstream's `agent.py` on the same conversations with the fake model
and compares every request.
