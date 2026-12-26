"""snagbox command line: `dl fm`, `dl get 720`, `dl id`, ..."""
from __future__ import annotations

import argparse
import contextlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

from yt_dlp.utils import DownloadError

from . import __version__
from .core import (
    normalize_url,
    BlockedError,
    GeoBlockedError,
    LimitError,
    Limits,
    NetworkError,
    clean_partials,
    default_dir,
    download,
    fetch_file,
    fmt_for_height,
    is_colab,
    is_termux,
    js_runtimes,
    cookies_path,
    has_impersonate,
    proxy_url,
    redact_proxy,
    ydl_base_opts,
    limit_message,
    list_files,
)
from .core import human_size

CFG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "snagbox"
LAST = CFG / "lasturl"


# ---------------------------------------------------------------- helpers ---
def say(msg: str = "") -> None:
    print(msg, flush=True)


def fail(msg: str, code: int = 1):
    print(f"✗ {msg}", file=sys.stderr, flush=True)
    raise SystemExit(code)


@contextlib.contextmanager
def wake_lock():
    """Keep Termux alive while the screen is off."""
    on = shutil.which("termux-wake-lock")
    if on:
        subprocess.run(["termux-wake-lock"], check=False)
    try:
        yield
    finally:
        if on:
            subprocess.run(["termux-wake-unlock"], check=False)


def save_url(url: str) -> None:
    CFG.mkdir(parents=True, exist_ok=True)
    LAST.write_text(url + "\n")


def resolve_url(url):
    if url:
        return url
    if LAST.exists() and LAST.read_text().strip():
        return LAST.read_text().strip()
    fail('No link saved yet. Run: dl fm "URL"')


def limits_from(args) -> Limits:
    return Limits(
        max_total=(getattr(args, "max_time", 0) or 0) * 60,
        stall=getattr(args, "stall", 0) or 0,
        max_size=int((getattr(args, "max_size", 0) or 0) * 1024**2),
    )


def outdir_from(args) -> Path:
    d = Path(args.dir).expanduser() if getattr(args, "dir", None) else default_dir()
    if is_termux() and not d.exists():
        fail(f"{d} not found. Run: termux-setup-storage  (or use --dir /some/folder)")
    return d


_FORMAT_ERROR = {"hit": False}


def run_guarded(fn, limits: Limits):
    """Run a download, turning errors into short friendly messages."""
    try:
        with wake_lock():
            return fn()
    except KeyboardInterrupt:
        say("\n⏹ Stopped. Run the same command again to resume.")
        raise SystemExit(130)
    except GeoBlockedError as e:
        fail(limit_message(e).replace("\n", " "))
    except BlockedError as e:
        say(limit_message(e))
        say("  Tips: switch Wi-Fi/mobile data, wait a few minutes, or pass your own cookies:")
        say("        dl get 480 --cookies cookies.txt   (see README, Troubleshooting)")
        raise SystemExit(1)
    except (LimitError, NetworkError) as e:
        fail(limit_message(e).replace("\n", " "))
    except FileNotFoundError as e:
        fail(str(e))
    except DownloadError as e:
        _FORMAT_ERROR["hit"] = "requested format is not available" in str(e).lower()
        fail("Download failed (reason above).")
    except Exception as e:  # noqa: BLE001
        fail(f"Download failed: {str(e).splitlines()[0] if str(e) else type(e).__name__}")


# --------------------------------------------------------------- commands ---
def cmd_fm(args):
    import yt_dlp

    args.url = normalize_url(args.url)   # same link handling as `dl get`

    save_url(args.url)
    try:
        base = ydl_base_opts(getattr(args, "cookies", None), getattr(args, "proxy", None))
    except FileNotFoundError as e:
        fail(str(e))
    opts = {**base, "listformats": True, "noplaylist": True}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.extract_info(normalize_url(args.url), download=False)
    except Exception as e:  # noqa: BLE001
        fail(f"Could not list formats: {str(e).splitlines()[0]}\n  Check the link, or run: dl update")
    say("\nLink saved. Next:  dl get 720   |   dl id <ID from table>")


def cmd_get(args):
    url, out, limits = resolve_url(args.url), outdir_from(args), limits_from(args)
    try:
        path = run_guarded(lambda: download(url, fmt_for_height(args.height), out, limits, cookies=args.cookies, prefer_compat=not args.any_codec, proxy=getattr(args, 'proxy', None)), limits)
    except SystemExit as se:
        if se.code not in (0, 130) and _FORMAT_ERROR["hit"]:
            say("  Tip: run `dl fm` and pick a row with `dl id <ID>`")
        raise
    say(f"\n✓ Saved: {path}")


def cmd_id(args):
    url, out, limits = resolve_url(args.url), outdir_from(args), limits_from(args)
    try:
        path = run_guarded(lambda: download(url, args.format, out, limits, cookies=args.cookies, prefer_compat=not args.any_codec, proxy=getattr(args, 'proxy', None)), limits)
    except SystemExit as se:
        if se.code not in (0, 130) and _FORMAT_ERROR["hit"]:
            say("  Tips:")
            say("  - Use only the FIRST column of the table (e.g. 136, not 812k)")
            say("  - 'video only' rows need audio:  dl id 136+140")
            say("  - Or skip IDs:  dl get 720")
        raise
    say(f"\n✓ Saved: {path}")


def _aria2_ok() -> bool:
    if not shutil.which("aria2c"):
        return False
    return subprocess.run(["aria2c", "--version"], capture_output=True).returncode == 0


def cmd_file(args):
    out, limits = outdir_from(args), limits_from(args)
    out.mkdir(parents=True, exist_ok=True)
    if _aria2_ok() and not limits.enabled:
        with wake_lock():
            rc = subprocess.call(["aria2c", "-c", "-x16", "-s16", "-k1M", "-d", str(out), args.url])
        raise SystemExit(rc)

    def prog(p):
        if p["total"]:
            print(f"\r  {p['percent']:5.1f}%  {human_size(p['done'])}/{human_size(p['total'])}", end="", flush=True)

    path = run_guarded(lambda: fetch_file(args.url, out, limits, prog), limits)
    say(f"\n✓ Saved: {path}")


def _cloud_download(module, args):
    out = outdir_from(args)
    try:
        listing = module.resolve(args.url)
        if listing.is_folder:
            say(f"{listing.title}: {len(listing.items)} files, {human_size(listing.size)}")
            out = out / listing.title
        with wake_lock():
            for i, item in enumerate(listing.items, 1):
                say(f"[{i}/{len(listing.items)}] {item.name} ({human_size(item.size) if item.size else '?'})")
                say(f"  saved: {module.fetch(item, out / item.folder)}")
    except Exception as e:  # noqa: BLE001
        fail(str(e))


def cmd_gd(args):
    from . import drive

    _cloud_download(drive, args)


def cmd_mega(args):
    from . import mega

    _cloud_download(mega, args)


def cmd_sniff(args):
    from . import sniff

    if args.referer:
        title, streams = "", [(args.url, args.referer)]
    else:
        title, streams = sniff.find_streams(args.url)
    if not streams:
        fail("No stream found in that page. Try: dl sniff STREAM_URL --referer PAGE_URL")
    for i, (stream, _) in enumerate(streams, 1):
        say(f"{i}. {sniff.kind(stream).upper()}  {stream}")
    pick = args.pick or (1 if len(streams) == 1 else None)
    if pick is None:
        if not sys.stdin.isatty():
            fail("Add --pick NUMBER to choose one.")
        answer = input("Number to download: ").strip()
        pick = int(answer) if answer.isdigit() else 0
    if not 1 <= pick <= len(streams):
        fail("No stream with that number.")
    stream, page = streams[pick - 1]
    try:
        with wake_lock():
            path = download(stream, "bv*+ba/b", outdir_from(args), referer=page)
        say(f"✓ Saved: {path}")
    except Exception as e:  # noqa: BLE001
        fail(str(e))


def cmd_queue(args):
    f = Path(args.file)
    if not f.is_file():
        fail(f"{f} not found")
    urls = [ln.strip() for ln in f.read_text().splitlines() if ln.strip() and not ln.startswith("#")]
    if not urls:
        fail("No links in file")
    out, limits = outdir_from(args), limits_from(args)
    fmt = fmt_for_height(args.height) if args.height else "bv*+ba/b"
    ok = bad = 0
    with wake_lock():
        for i, u in enumerate(urls, 1):
            say(f"\n[{i}/{len(urls)}] {u}")
            try:
                download(u, fmt, out, limits, cookies=args.cookies, prefer_compat=not args.any_codec, proxy=getattr(args, 'proxy', None))
                ok += 1
            except KeyboardInterrupt:
                say("\n⏹ Stopped.")
                raise SystemExit(130)
            except Exception as e:  # noqa: BLE001
                bad += 1
                say(f"  {limit_message(e).splitlines()[0]}")
    say(f"\nDone: {ok} ok, {bad} failed.")


def _load(out: Path):
    files = list_files(out, 30)
    return files


def cmd_ls(args):
    out = outdir_from(args)
    files = _load(out)
    if not files:
        say(f"No files in {out}")
        return
    for i, p in enumerate(files, 1):
        say(f"{i:2d}) {human_size(p.stat().st_size):>6}  {p.name}")
    say("(newest 30 shown)")


def cmd_rm(args):
    out = outdir_from(args)
    files = _load(out)
    if not files:
        say(f"No files in {out}")
        return
    cmd_ls(args)
    raw = input("\nNumber(s) to delete (e.g. 2 or 1 3), Enter to cancel: ").strip()
    if not raw:
        say("Cancelled.")
        return
    picked = []
    for tok in raw.split():
        if not tok.isdigit() or not (1 <= int(tok) <= len(files)):
            fail(f"'{tok}' is not in the list")
        picked.append(files[int(tok) - 1])
    say("Will delete:")
    for p in picked:
        say(f"  {p.name}")
    if input("Sure? [y/N] ").strip().lower() != "y":
        say("Cancelled.")
        return
    for p in picked:
        p.unlink(missing_ok=True)
    say("✓ Deleted.")


def cmd_clean(args):
    out = outdir_from(args)
    leftovers = [p for p in out.iterdir() if p.is_file()] if out.is_dir() else []
    from .core import _is_partial

    leftovers = [p for p in leftovers if _is_partial(p.name)]
    if not leftovers:
        say("✓ Nothing to clean.")
        return
    say(f"Leftover partial files in {out}:")
    for p in leftovers:
        say(f"  {p.name}")
    if not args.yes and input("Delete these? [y/N] ").strip().lower() != "y":
        say("Cancelled.")
        return
    clean_partials(out)
    say("✓ Cleaned.")


def cmd_bot(args):
    try:
        from .bot import main as bot_main
    except ImportError:
        fail('Bot extras missing. Run: pip install "snagbox[bot]"')
    try:
        import pyrogram  # noqa: F401
    except ImportError:
        fail('Bot extras missing. Run: pip install "snagbox[bot]"')
    raise SystemExit(bot_main())


def cmd_update(args):
    pkgs = ["snagbox", "yt-dlp[default,curl-cffi]" if not is_termux() else "yt-dlp", "yt-dlp-ejs"]
    raise SystemExit(subprocess.call([sys.executable, "-m", "pip", "install", "-U", *pkgs]))


def cmd_doctor(args):
    import yt_dlp

    bad = 0

    def ok(msg): say(f"✓ {msg}")

    def no(msg):
        nonlocal bad
        bad += 1
        say(f"✗ {msg}")

    env = "Termux" if is_termux() else "Colab" if is_colab() else sys.platform
    ok(f"snagbox {__version__} on {env}, Python {sys.version.split()[0]}")
    ok(f"yt-dlp {yt_dlp.version.__version__}")
    ok("ffmpeg") if shutil.which("ffmpeg") else no("ffmpeg missing (needed to merge video+audio). Termux: pkg install ffmpeg")
    if shutil.which("aria2c"):
        ok("aria2c") if _aria2_ok() else no("aria2c broken. Termux: pkg upgrade -y && pkg install --reinstall openssl aria2")
    else:
        say("· aria2c not installed (optional, faster direct downloads)")
    try:
        import cryptography  # noqa: F401

        ok("cryptography (Mega links)")
    except ImportError:
        say("· Mega links need cryptography. Termux: pkg install python-cryptography")
    rt = js_runtimes()
    if rt:
        ok(f"JavaScript runtime: {next(iter(rt))}")
    else:
        no("no JavaScript runtime. YouTube needs one. Termux: pkg install nodejs")
    import importlib.util

    if importlib.util.find_spec("yt_dlp_ejs"):
        ok("yt-dlp-ejs (YouTube challenge solver)")
    else:
        no("yt-dlp-ejs missing: pip install -U yt-dlp-ejs")
    if has_impersonate():
        ok("curl_cffi (browser impersonation)")
    else:
        say("· curl_cffi not installed (some sites need it): pip install \"yt-dlp[default,curl-cffi]\"")
    px = proxy_url()
    say(f"· proxy: {redact_proxy(px)}" if px else "· proxy: none (set SNAGBOX_PROXY if Colab IP is geo-blocked)")
    cf = cookies_path()
    say(f"· cookies: {cf}" if cf else "· cookies: none (only needed if YouTube shows a bot check)")
    d = outdir_from(args)
    if d.exists():
        free = shutil.disk_usage(d).free
        ok(f"download folder: {d}  ({human_size(free)} free)")
    else:
        no(f"download folder missing: {d}")
    say("All good." if not bad else "Fix the ✗ items above.")
    raise SystemExit(1 if bad else 0)


# ----------------------------------------------------------------- parser ---
def height_arg(value: str) -> int:
    """Accept 480, 480p, 480P."""
    v = value.strip().lower()
    if v.endswith("p"):
        v = v[:-1]
    if not v.isdigit() or int(v) < 1:
        raise argparse.ArgumentTypeError(f"'{value}' is not a quality. Use a number like 480 or 480p")
    return int(v)


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dir", help="download folder (default: auto, or env SNAGBOX_DIR)")
    common.add_argument("--cookies", metavar="FILE", help="cookies.txt (for bot checks / logins)")
    common.add_argument("--proxy", metavar="URL", help="HTTP/SOCKS5 proxy URL (or env SNAGBOX_PROXY)")

    limits = argparse.ArgumentParser(add_help=False)
    limits.add_argument("--max-time", type=float, default=0, metavar="MIN", help="cancel after MIN minutes")
    limits.add_argument("--stall", type=float, default=0, metavar="SEC", help="cancel if no data for SEC seconds")
    limits.add_argument("--max-size", type=float, default=0, metavar="MB", help="refuse files bigger than MB")

    codec = argparse.ArgumentParser(add_help=False)
    codec.add_argument("--any-codec", action="store_true",
                       help="let yt-dlp pick any codec (smaller files, may not play on older phones)")

    p = argparse.ArgumentParser(
        prog="dl",
        description="snagbox: phone-first downloader built on yt-dlp.",
        epilog="Only download content you have the right to download.",
    )
    p.add_argument("-V", "--version", action="version", version=f"snagbox {__version__}")
    sub = p.add_subparsers(dest="cmd", metavar="command")

    s = sub.add_parser("fm", parents=[common], help="list formats and save the link")
    s.add_argument("url")
    s.set_defaults(fn=cmd_fm)

    s = sub.add_parser("get", parents=[common, limits, codec], help="download best quality up to HEIGHT (e.g. 720)")
    s.add_argument("height", type=height_arg)
    s.add_argument("url", nargs="?")
    s.set_defaults(fn=cmd_get)

    s = sub.add_parser("id", parents=[common, limits, codec], help="download an exact format ID (e.g. 136+140)")
    s.add_argument("format")
    s.add_argument("url", nargs="?")
    s.set_defaults(fn=cmd_id)

    s = sub.add_parser("file", parents=[common, limits], help="direct file link (aria2 if available, resumable)")
    s.add_argument("url")
    s.set_defaults(fn=cmd_file)

    s = sub.add_parser("gd", parents=[common], help="Google Drive file (--folder for folders)")
    s.add_argument("url")
    s.add_argument("--folder", action="store_true")
    s.set_defaults(fn=cmd_gd)

    s = sub.add_parser("mega", parents=[common], help="public Mega file or folder link")
    s.add_argument("url")
    s.set_defaults(fn=cmd_mega)

    s = sub.add_parser("sniff", parents=[common], help="find and download video on an unsupported page")
    s.add_argument("url", help="page link, or a stream link with --referer")
    s.add_argument("--referer", help="the page a stream link came from")
    s.add_argument("--pick", type=int, help="stream number to download")
    s.set_defaults(fn=cmd_sniff)

    s = sub.add_parser("queue", parents=[common, limits, codec], help="download every link in a text file")
    s.add_argument("file")
    s.add_argument("height", type=height_arg, nargs="?")
    s.set_defaults(fn=cmd_queue)

    s = sub.add_parser("ls", parents=[common], help="list downloaded files, newest first")
    s.set_defaults(fn=cmd_ls)

    s = sub.add_parser("rm", parents=[common], help="pick files by number and delete them")
    s.set_defaults(fn=cmd_rm)

    s = sub.add_parser("clean", parents=[common], help="delete leftover .part/.ytdl/.aria2 files")
    s.add_argument("-y", "--yes", action="store_true")
    s.set_defaults(fn=cmd_clean)

    s = sub.add_parser("help", help="show all commands")
    s.set_defaults(fn=lambda args: p.print_help())

    s = sub.add_parser("bot", help="run the Telegram bot (needs snagbox[bot])")
    s.set_defaults(fn=cmd_bot)

    s = sub.add_parser("update", help="update snagbox and yt-dlp")
    s.set_defaults(fn=cmd_update)

    s = sub.add_parser("doctor", parents=[common], help="check that everything works")
    s.set_defaults(fn=cmd_doctor)
    return p


def check_for_update(args) -> None:
    """Warn (or auto-update) on normal commands typed in a terminal. The bot does its own check."""
    if args.fn in (cmd_update, cmd_bot) or not sys.stderr.isatty():
        return
    from . import updates

    latest = updates.newer_version()
    if not latest:
        return
    if updates.auto_update_enabled() and updates.install(latest):
        print(f"✓ Updated to snagbox {latest}. It applies from your next command.", file=sys.stderr)
    else:
        print(updates.warning(latest), file=sys.stderr)


def main(argv=None) -> int:
    parser = build_parser()
    args, extra = parser.parse_known_args(argv)
    if extra:  # allow options between positionals: dl get 720 --dir X URL
        if hasattr(args, "url") and args.url is None and len(extra) == 1 and not extra[0].startswith("-"):
            args.url = extra[0]
        else:
            parser.error("unrecognized arguments: " + " ".join(extra))
    if not getattr(args, "fn", None):
        parser.print_help()
        return 0
    check_for_update(args)
    try:
        args.fn(args)
    except KeyboardInterrupt:
        say("\n⏹ Stopped.")
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
