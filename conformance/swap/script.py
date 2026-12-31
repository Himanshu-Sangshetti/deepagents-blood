"""What the scripted model answers the applications of `apps.py`, by the text of the user's message."""

from typing import Any


def ask(agent: str, task: str) -> tuple[str, dict[str, str]]:
    return "task", {"subagent_type": agent, "description": task}


SCRIPT: dict[str, list[str | list[tuple[str, dict[str, Any]]]]] = {
    # The desk
    "where is A1": [[("find_order", {"order": "A1"})], [("open_ticket", {"title": "late A1"})], [("find_order", {"order": "A1"})], "On its way."],
    "refund A1": [[("find_order", {"order": "A1"}), ("refund", {"order": "A1", "amount": 40})], "Refunded."],
    "refund only": [[("refund", {"order": "A1", "amount": 40})], "Refunded."],
    "refund both": [[("refund", {"order": "A1", "amount": 1}), ("refund", {"order": "B2", "amount": 2})], "Both are done."],
    "refund badly": [[("refund", {"order": "A1", "amount": -1})], "That failed."],
    "wrong arguments": [[("refund", {"order": "A1", "amount": "many"}), ("no_such_tool", {})], "I misspoke."],
    "thanks": ["You are welcome."],
    "write a note": [[("write_file", {"file_path": "/notes.txt", "content": "first\nsecond\n"})], [("edit_file", {"file_path": "/notes.txt", "old_string": "first", "new_string": "1st"})], "Noted."],
    "read the note": [[("read_file", {"file_path": "/notes.txt"}), ("ls", {"path": "/"})], "Read."],
    # The team
    "weigh and file": [[ask("analyst", "weigh the tides"), ask("clerk", "file the tides")], "Weighed and filed."],
    "weigh the tides": [[("search", {"query": "tides"})], [("Finding", {"claim": "tides rise", "confidence": 2})], [("Finding", {"claim": "tides rise", "confidence": 0.5})]],
    "file the tides": [[("search", {"query": "tides"})], "Filed."],
    "print it yourself": [[("confirm", {"claim": "water is wet"})], "Printed."],
    "let the editor print": [[ask("editor", "print the tides")], "The editor printed it."],
    "print the tides": [[("confirm", {"claim": "tides rise"})], "Printed by the editor."],
    "ask two editors": [[ask("editor", "print the tides"), ask("editor", "print the moon")], "Both printed."],
    "print the moon": [[("confirm", {"claim": "the moon is far"})], "The moon is printed."],
    "ask nobody": [[ask("ghost", "boo")], "There is no ghost."],
    "let the judge decide": [[ask("judge", "judge the tides")], "Judged."],
    "judge the tides": [[("search", {"query": "tides"})], '{"claim": "tides rise", "confidence": 0.9}'],
    "let the judge ramble": [[ask("judge", "judge the moon")], "Judged."],
    "judge the moon": [[("search", {"query": "moon"})], [("Finding", {"claim": "the moon is far", "confidence": 0.9})]],
    # The report
    "write the report": [
        [("write_todos", {"todos": [{"content": "draft", "status": "in_progress"}]})],
        [("progress", {"done": 50})],
        [("write_file", {"file_path": "/memories/style.md", "content": "short\n"})],
        [("write_file", {"file_path": "/draft.md", "content": "# Tides\n"})],
        [("Report", {"title": "Tides", "pages": 0})],
        [("Report", {"title": "Tides", "pages": 3, "tags": ["sea"]})],
    ],
    "write another": [[("read_file", {"file_path": "/memories/style.md"}), ("read_file", {"file_path": "/draft.md"})], [("Report", {"title": "Moon", "pages": 1})]],
    # The coder
    "make it two": [
        [("grep", {"pattern": "return", "output_mode": "content"}), ("read_file", {"file_path": "/app.py"})],
        [("edit_file", {"file_path": "/app.py", "old_string": "return 1", "new_string": "return 2"})],
        [("execute", {"command": "cat app.py; exit 3"})],
        "Two it is.",
    ],
    "what changed": [[("glob", {"pattern": "**/*.py"}), ("execute", {"command": "wc -l < app.py"})], "One line."],
    # The archive
    "open the secret": [[("read_file", {"file_path": "/secret/key.txt"}), ("read_file", {"file_path": "/open.txt"})], [("write_file", {"file_path": "/new.txt", "content": "new"})], "Done."],
}
