"""`video-studio uploads list|add|delete` (CLI-07): your uploaded source and voiceover files, over
GET/POST/DELETE /v1/uploads. `add` uses the same resumable upload as `caption` and prints the id for later jobs."""

import argparse
from pathlib import Path


def _list(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output

    rows = cli._client().uploads(limit=args.limit)
    cli_output.emit_table(
        rows,
        ("id", "kind", "filename", "status", "size_bytes", "duration_s", "created_at"),
        lambda u: (
            str(u.get("id", "")),
            str(u.get("kind") or ""),
            str(u.get("filename", "")),
            str(u.get("status", "")),
            str(u.get("size_bytes", "")),
            f"{u['duration_ms'] / 1000:.1f}" if u.get("duration_ms") else "",
            str(u.get("created_at") or ""),
        ),
        title="Uploads",
        empty_message="no uploads",
        args=args,
    )
    return 0


def _add(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output

    console = cli._console()
    src = Path(args.file).expanduser()
    if not src.is_file():
        if cli_output.is_json(args):
            return cli_output.emit_error(FileNotFoundError(f"no such file: {src}"), args=args, code="file_not_found")
        console.print(f"[red]no such file:[/] {src}")
        return 1
    if cli_output.is_json(args) or cli_output.is_quiet(args):
        up = cli._client().upload(src)
    else:
        up = cli.upload_with_progress(cli._client(), src, console)
    if up.get("status") != "ready":
        if cli_output.is_json(args):
            return cli_output.emit_error(
                RuntimeError(f"upload rejected: {up.get('error') or up}"), args=args, code="upload_rejected"
            )
        console.print(f"[red]upload rejected:[/] {up.get('error') or up}")
        return 1
    cli_output.emit(up, lambda: console.print(f"upload [magenta]{up['id']}[/] ready"), args=args, quiet_value=up["id"])
    return 0


def _delete(args: argparse.Namespace) -> int:
    from video_studio import cli, cli_output

    console = cli._console()
    question = f"Delete upload {args.upload_id[:8]} from the server? It cannot be recovered."
    if not cli.confirm_delete(console, question, args.yes):
        return 1
    cli._client().delete_upload(args.upload_id)
    cli_output.emit(
        {"id": args.upload_id, "deleted": True},
        lambda: console.print(f"upload {args.upload_id[:8]} deleted"),
        args=args,
        quiet_value=args.upload_id,
    )
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    from video_studio.cli import limit_1_100, subcommands

    g = subcommands(sub, "uploads", help="Your uploaded source and voiceover files: list, add or delete")
    p = g.add_parser("list", help="List your uploads")
    p.add_argument("--limit", type=limit_1_100, default=20, help="how many to show (1-100, default 20)")
    p.set_defaults(func=_list)
    p = g.add_parser("add", help="Upload a video or .wav/.mp3/.m4a/.flac voiceover and print its id")
    p.add_argument("file")
    p.set_defaults(func=_add)
    p = g.add_parser("delete", help="Delete an upload (refused while a job is using it)")
    p.add_argument("upload_id")
    p.add_argument("--yes", action="store_true", help="do not ask")
    p.set_defaults(func=_delete)
