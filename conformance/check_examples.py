"""The ports under examples/ against upstream's examples on the same conversations with the fake model: both must send the
same requests and print the same answer."""

import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

REPO = Path(__file__).resolve().parent.parent
UPSTREAM = REPO / ".upstream/repo"
sys.path[:0] = [str(REPO / "conformance"), str(UPSTREAM / "libs/deepagents"), str(REPO / ".upstream/example-deps")]

import langchain_anthropic  # noqa: E402
from deepagents.middleware import filesystem  # noqa: E402
from fake_model import server  # noqa: E402
from langchain_openai import ChatOpenAI  # noqa: E402

# Reading videos is not ported, so upstream runs as without its optional packages.
filesystem.video_dependencies_available = lambda: False

MODEL = "gpt-4.1"
BINARY = os.environ.get("DEEPAGENTS_TEXT_TO_SQL") or str(REPO / "build/gate/text-to-sql-agent")

# Chinook's own style, with its bracketed names, beside the other ways SQLite lets a table be written.
DATABASE = """
CREATE TABLE [Artist] ([ArtistId] INTEGER  NOT NULL, [Name] NVARCHAR(120),
    CONSTRAINT [PK_Artist] PRIMARY KEY  ([ArtistId]));
CREATE TABLE [Album] ([AlbumId] INTEGER  NOT NULL, [Title] NVARCHAR(160)  NOT NULL, [ArtistId] INTEGER  NOT NULL,
    CONSTRAINT [PK_Album] PRIMARY KEY  ([AlbumId]),
    FOREIGN KEY ([ArtistId]) REFERENCES [Artist] ([ArtistId]) ON DELETE NO ACTION ON UPDATE NO ACTION);
CREATE TABLE [Invoice] ([InvoiceId] INTEGER  NOT NULL, [CustomerId] INTEGER  NOT NULL, [InvoiceDate] DATETIME  NOT NULL,
    [BillingCity] NVARCHAR(40), [Total] NUMERIC(10,2)  NOT NULL, CONSTRAINT [PK_Invoice] PRIMARY KEY  ([InvoiceId]));
CREATE TABLE [PlaylistTrack] ([PlaylistId] INTEGER  NOT NULL, [TrackId] INTEGER  NOT NULL,
    CONSTRAINT [PK_PlaylistTrack] PRIMARY KEY  ([PlaylistId], [TrackId]),
    FOREIGN KEY ([TrackId]) REFERENCES [Album] ([AlbumId]), FOREIGN KEY ([PlaylistId]) REFERENCES [Artist] ([ArtistId]));
CREATE TABLE "order" (id integer primary key, "Select" varchar(10) not null default 'x y', n int default 5,
    t datetime default current_timestamp, d date, f float, r real, dp double precision, bo boolean, u unsigned big int,
    untyped, c char(3), dec decimal(8), txt text, neg int default -1, e numeric default (1+1), b blob,
    price numeric(10,2) default 0.99);
CREATE TABLE empty (id int, o int references "order"(id), p int references Artist);
CREATE VIEW ignored AS SELECT 1;
"""

LONG = "word " * 90
ROWS = [
    ("INSERT INTO Artist VALUES (?, ?)", [(1, "AC/DC"), (2, "Accept"), (3, None), (4, 'Ann "O\'Neil" é 😀')]),
    ("INSERT INTO Album VALUES (?, ?, ?)", [(1, "For Those About To Rock", 1), (2, "Balls to the Wall", 2), (3, LONG, 2)]),
    ("INSERT INTO Invoice VALUES (?, ?, ?, ?, ?)", [(1, 2, "2009-01-01 00:00:00", "Stuttgart", 1.98), (2, 4, "2009-01-02 10:11:12.5", None, 4), (3, 4, "2009-01-03", "Oslo", 0.125)]),
    ('INSERT INTO "order" (id, "Select", t, d, f, r, dp, bo, u, untyped, c, dec, txt, b) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', [
        (1, "it's", "2009-01-01 00:00:00", "2009-02-03", 5, 2, 1e20, 1, 7, 3, "ab", 3, "line\ntwo\ttab", b"\x00\xff'a\\"),
        (2, "b", None, None, 0.1, 1e-7, 3.14, 0, None, None, None, None, None, None),
        (3, "c", None, None, 1e16, 1.0 / 3, -0.0, None, None, None, None, 2.5, "z" * 400, b""),
    ]),
]


def call(name: str, arguments: dict) -> list:
    return [(name, arguments)]


def query(sql: str) -> list:
    return call("sql_db_query", {"query": sql})


CASES = {
    "which tables are there": [call("sql_db_list_tables", {}), call("sql_db_list_tables", {"tool_input": "x"}), "Seven."],
    "show me every schema": [call("sql_db_schema", {"table_names": "Artist, Album, Invoice, PlaylistTrack, order, empty"}), "Done."],
    "schema of one and of none": [
        call("sql_db_schema", {"table_names": " Album ,Album"}), call("sql_db_schema", {"table_names": "Album, nope"}),
        call("sql_db_schema", {}), call("sql_db_schema", {"table_names": 3}), call("sql_db_query", {}), "ok",
    ],
    "run some queries": [
        query("select * from Artist order by ArtistId"), query('select * from "order"'), query("select Title from Album"),
        query("select count(*), sum(Total), avg(Total), 1.0/3 from Invoice"), query("select 1 where 0"),
        query("select Name from Artist where ArtistId = 1"), query("select a.Name, count(*) from Artist a join Album b on a.ArtistId = b.ArtistId group by a.Name order by 2 desc limit 5"),
        "done",
    ],
    "write and break things": [
        query("update Artist set Name = 'Acc' where ArtistId = 2"), query("select Name from Artist where ArtistId = 2"),
        query("select nope from Artist"), query("insert into Artist values (1, 'twice')"), "done",
    ],
    "check my query": [call("sql_db_query_checker", {"query": "SELECT {x} FROM Artist"}), "fine"],
    "read the skill": [call("ls", {"path": "/skills/"}), call("read_file", {"file_path": "/skills/query-writing/SKILL.md"}), "read"],
}


class Recorded(server.Model):
    def __init__(self) -> None:
        super().__init__(0, "files", 0, 0, {name: steps for name, steps in CASES.items()})
        self.requests: list[dict] = []

    def respond(self, request: dict) -> tuple[int, dict]:
        self.requests.append(request)
        return super().respond(request)


def fill(folder: Path) -> None:
    db = sqlite3.connect(folder / "chinook.db")
    db.executescript(DATABASE)
    for sql, rows in ROWS:
        db.executemany(sql, rows)
    db.commit()
    db.close()


def upstream(folder: Path, question: str, url: str) -> str:
    """`agent.py`, with the fake model where it asks for Claude."""
    shutil.copy(UPSTREAM / "examples/text-to-sql-agent/agent.py", folder)
    langchain_anthropic.ChatAnthropic = lambda **options: ChatOpenAI(
        model=MODEL, temperature=options["temperature"], base_url=url, api_key="fake", use_responses_api=False)
    spec = importlib.util.spec_from_file_location("text_to_sql_upstream", folder / "agent.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result = module.create_sql_deep_agent().invoke({"messages": [{"role": "user", "content": question}]})
    return result["messages"][-1].content


def blood(folder: Path, question: str, url: str) -> str:
    env = {"PATH": os.environ["PATH"], "OPENAI_API_KEY": "fake", "OPENAI_BASE_URL": url, "MODEL": MODEL}
    done = subprocess.run([BINARY, question], cwd=folder, env=env, capture_output=True, text=True, timeout=60)
    if done.returncode:
        return f"exit {done.returncode}: {done.stderr}"
    return done.stdout.removesuffix("\n")


def comparable(request: dict) -> dict:
    """What both sides must send alike. SQLite's wording of an error is its own: `bsqlite` words it differently."""
    text = json.dumps({key: request.get(key) for key in ("model", "temperature", "messages", "tools", "stream")}, sort_keys=True)
    return json.loads(re.sub(r"(Error: \(sqlite3\.\w+\)) .*?(\\n\[SQL: )", r"\1 <message>\2", text))


def side(run, question: str) -> tuple[str, list]:
    model = Recorded()
    threading.Thread(target=model.serve_forever, daemon=True).start()
    previous = os.getcwd()
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp).resolve()
        example = REPO / "examples/text-to-sql-agent"
        shutil.copy(example / "AGENTS.md", folder)
        shutil.copytree(example / "skills", folder / "skills")
        fill(folder)
        os.chdir(folder)
        try:
            answer = run(folder, question, model.url)
        finally:
            os.chdir(previous)
            model.shutdown()
            model.server_close()
    requests = [comparable(request) for request in model.requests]
    return answer, json.loads(json.dumps(requests).replace(str(folder), "<folder>"))


def first_difference(a: object, b: object, at: str = "") -> str:
    if type(a) is type(b) and isinstance(a, dict) and a.keys() == b.keys():
        return next((first_difference(a[k], b[k], f"{at}.{k}") for k in a if a[k] != b[k]), "")
    if type(a) is type(b) and isinstance(a, list) and len(a) == len(b):
        return next((first_difference(x, y, f"{at}[{i}]") for i, (x, y) in enumerate(zip(a, b)) if x != y), "")
    return f"{at}\n  upstream: {json.dumps(a)[:1500]}\n  blood:    {json.dumps(b)[:1500]}"


def assets() -> list[str]:
    """The files a port shares with upstream's example are upstream's."""
    theirs = UPSTREAM / "examples/text-to-sql-agent"
    ours = REPO / "examples/text-to-sql-agent"
    shared = [theirs / "AGENTS.md", *sorted((theirs / "skills").rglob("*.md"))]
    return [str(path.relative_to(theirs)) for path in shared
            if not (ours / path.relative_to(theirs)).is_file() or (ours / path.relative_to(theirs)).read_bytes() != path.read_bytes()]


def main() -> int:
    failed = [f"asset {name} differs from upstream's" for name in assets()]
    for question in CASES:
        expected, sent = side(upstream, question)
        answer, got = side(blood, question)
        if sent != got or expected != answer:
            failed.append(f"{question}: {first_difference([expected, *sent], [answer, *got])}")
    for failure in failed:
        print(f"FAIL {failure}")
    print(f"examples: {len(CASES)} conversations, {len(failed)} failures")
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
