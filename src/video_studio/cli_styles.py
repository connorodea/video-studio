"""`video-studio styles`: the video types and AI models in plain words (UPS-696).

video-studio styles                      list the video types and the models
video-studio styles show ID              one type: its looks and example clips
video-studio styles make-like [ID] [--from FILE_OR_URL] [--topic TEXT] [--out DIR]
"""

import argparse


def _list(args: argparse.Namespace) -> int:
    from rich.table import Table

    from video_studio import cli

    client = cli._client()
    types = client.catalog_types()
    models = client.catalog_models()
    styles = Table(title="Video styles")
    for col in ("style", "id", "what it is"):
        styles.add_column(col)
    for row in types:
        styles.add_row(row["name"], row["id"], row["description"])
    cli._console().print(styles)

    ai = Table(title="AI models and engines")
    for col in ("model", "made by", "status", "good for"):
        ai.add_column(col)
    for row in models:
        status = "ready now" if row["wired"] else "not set up here"
        ai.add_row(row["name"], row["vendor"], status, row["strengths"])
    cli._console().print(ai)
    cli._console().print('Make one: video-studio styles make-like ID --topic "your subject"')
    cli._console().print(
        'Or match a reference video: video-studio styles make-like --from clip.mp4 --topic "your subject"'
    )
    return 0


def _show(args: argparse.Namespace) -> int:
    from rich.table import Table

    from video_studio import cli

    detail = cli._client().catalog_type(args.type_id)
    cli._console().print(f"[bold]{detail['name']}[/]  ({detail['id']})")
    cli._console().print(detail["description"])
    looks = ", ".join(
        t["name"] + (" (default)" if t["id"] == detail["default_template"] else "") for t in detail["templates"]
    )
    cli._console().print(f"Looks: {looks}")
    for title, empty, rows in (
        ("Example clips", "No example clips yet.", detail["references"]),
        ("More like this", "Nothing more like this yet.", detail["more_like_this"]),
    ):
        if not rows:
            cli._console().print(empty)
            continue
        table = Table(title=title)
        for col in ("model", "cost", "prompt", "link"):
            table.add_column(col)
        for row in rows:
            table.add_row(
                row["model"], f"${row['cost_usd']:.2f}", row["prompt"], row.get("url") or row.get("file") or ""
            )
        cli._console().print(table)
    return 0


def _make_like(args: argparse.Namespace) -> int:
    from video_studio import catalog, cli
    from video_studio.client import ClientError

    from_ref = getattr(args, "from_ref", None)
    out_dir = getattr(args, "out", None)
    if not args.type_id and not from_ref:
        raise ClientError("Choose a style id or pass --from with a video file or link, then try again.")
    if from_ref is not None or out_dir is not None:
        try:
            out = catalog.make_like(args.type_id, args.topic, from_ref=from_ref, out_dir=out_dir)
        except (KeyError, catalog.ReferenceSpecError) as exc:
            msg = exc.args[0] if isinstance(exc, KeyError) else str(exc)
            raise ClientError(str(msg)) from None
    else:
        out = cli._client().make_like(args.type_id, args.topic)
    cli._console().print(out["prompt"], markup=False, highlight=False)
    if out.get("video_path"):
        cli._console().print(f"Saved your new video to {out['video_path']}.", markup=False, highlight=False)
    else:
        subject = args.topic.strip() if args.topic and args.topic.strip() else "your subject"
        cli._console().print(f'To make it now: video-studio make "{subject}" --template {out["template"]}')
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "styles", help="Video types and AI models in plain words; make-like writes a prompt to start from"
    )
    p.set_defaults(func=_list)
    ss = p.add_subparsers(dest="styles_cmd")
    s = ss.add_parser("show", help="One video type: its looks and example clips")
    s.add_argument("type_id", metavar="ID")
    s.set_defaults(func=_show)
    m = ss.add_parser("make-like", help="Print a ready-to-use prompt for a video type or reference video")
    m.add_argument("type_id", metavar="ID", nargs="?", default=None, help="video style id (optional with --from)")
    m.add_argument("--from", dest="from_ref", metavar="FILE_OR_URL", help="reference video file or link to match")
    m.add_argument("--topic", help="what the new video is about")
    m.add_argument("--out", help="make the new MP4 right away into this folder")
    m.set_defaults(func=_make_like)
