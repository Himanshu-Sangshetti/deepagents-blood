# What is and is not protected

This describes the `deepagents` binary (`run` and `rpc`) and the backends in `src/`. It was checked by attacking them as
a hostile model, a hostile workspace and hostile model and MCP servers, with fake servers only.

The short version: without `EXECUTE=1`, the file tools stay inside `ROOT`. With it, there is **no sandbox at all**.
Anything a model reads can steer it, so treat the workspace, tool results and MCP servers as input to the model, and
give the process only what you would give that input.

## Protected

| Area | What holds |
| --- | --- |
| Paths | With virtual mode (always on in `run`), `..`, links that leave `ROOT`, dangling ones included, links whose target cannot be read, and links reached only past `PATH_MAX` are refused. A dangling link that stays inside `ROOT` is followed: writing through it creates its target. `glob` and `ls` do not follow directory links. |
| Search | ripgrep does not follow links. The built-in search opens a file only after checking it is in `ROOT`, and reads no more than the size limit, or 10 MiB when that is more. |
| Videos | Only with `VIDEO=1`. `read_file` gives a video to FFmpeg as bytes in memory: only demuxers of self-contained formats are tried, so a playlist or a manifest (HLS, DASH, ffconcat) is refused, and a reference inside a container opens no file or address. Frames over 4096 px are refused, our decoder and those for the streams a header names take none over 8192×8192, and no single FFmpeg allocation is over 512 MiB. Several such frames can still be held at once. A crash in FFmpeg itself would still end the program: keep its packages up to date. |
| Special files | A pipe or device in `ROOT` is not read, searched or downloaded. |
| Commands | `execute` runs only with `EXECUTE=1`. Otherwise the model gets an error, also from subagents. |
| Command output | Each pipe keeps only what can be shown. A timeout kills the process group, and so does the death of the agent. |
| Sandbox scripts | Paths, patterns and contents with quotes, `$()`, backticks or newlines are passed as data, not run. |
| Permissions | Deny rules hold for other spellings of a path and for links to it. The answers matched upstream's on the inputs compared. |
| Approval | `INTERRUPT_ON` also holds the calls of subagents, and a gated call made in one turn with others. |
| API key | Sent only over https or to this machine. Redirects are not followed. A key of four characters or more is replaced by `***` in model errors. |
| TLS | A certificate that is not trusted is refused. |
| MCP | A stdio server gets only `HOME`, `LOGNAME`, `PATH`, `SHELL`, `TERM`, `USER` and its configured variables. HTTP redirects stay on the same origin. Query strings and user names are left out of errors. Message size, page count, tool count and schema expansion are limited. |
| Saved conversations | The `CHECKPOINTS` files are mode `0600`, in a new directory of mode `0700`. |
| Parsing | Deeply nested JSON and YAML, huge brace patterns and pathological globs are refused or finish quickly. |

## Not protected

- **`EXECUTE=1` is your account.** A command can read and change anything you can, and use the network. It inherits the
  whole environment, `API_KEY` included. Removing the variable would not help: a command can read it from
  `/proc/$PPID/environ`. `ROOT` and permission rules do not limit commands, so upstream and this port refuse permission
  rules on a backend that can run them, except rules confined to the routes of a composite backend.
- **A process that leaves its group survives a timeout**, for example with `setsid`.
- **`run` has no permission rules.** Without `INTERRUPT_ON`, the model may read every file in `ROOT`, `.env` included,
  and write or delete any of them. `delete` on `/` removes `ROOT` itself, as upstream does.
- **`delete` on a link removes what it points to** when that is inside `ROOT`, as upstream does.
- **Do not keep `CHECKPOINTS` inside `ROOT`.** The model could read or rewrite the saved conversation, pending
  approvals included.
- **What the agent stores in `ROOT` is world-readable.** Files are created with mode `0644` (less your umask), as
  upstream does. That covers `large_tool_results` and `conversation_history`, which hold what tools returned and what was
  said, secrets included.
- **Memory is bounded for some inputs only.** As upstream, `read_file` and `download_files` read a whole file before
  cutting it: reading one line of a 3 GB file took over 9 GB. ripgrep holds a matching line whole, however long. Set a
  memory limit on the process when the workspace is not yours.
- **Path checks and use are two steps**, so another process that swaps a file or a directory for a link or a pipe in
  between can redirect or stall a call. `read_file`, `write_file`, `edit_file` and downloads refuse a link in the last
  component when they open. `grep`, its context lines, `ls`, `glob` and `delete` do not, and nothing guards the
  directories above. A hard link inside `ROOT` is a file of the root.
- **Follow-ups from review.** `grep` with `context_lines` reads a matching file again with no size bound. A link to
  `<long name>/..` ends the run.
- **MCP servers are trusted to the extent you configure them.** They see the arguments of their tools, a tool of theirs
  can take the name of a built-in one, their stderr is yours, and configured headers go over plain http if the URL says so.
- **Sandbox backends** trust the sandbox to run the scripts and answer honestly.
- **`rpc` trusts its caller**, which is the Python process that started it. It is not a server.

## Differences from upstream

- A write to a pipe fails with `EINVAL`. Upstream waits for a reader.
- `grep` of a pipe or a device answers no matches. Upstream hands it to ripgrep, which waits for a writer.
- The built-in search skips a file that holds more than its size says once it passes 10 MiB, or the size limit when that
  is more. Upstream reads on.
- A link whose target is not UTF-8 is refused.
- Downloading or uploading a name too long for the disk answers `invalid_path`. Upstream raises `OSError`.
- A path through a link to a name longer than 255 bytes, with more after it, is refused as outside the root.
