"""Windows hot-folder entry point shared by Dispersed adapters."""

import argparse
from contextlib import contextmanager
import math
import os
import sys
from pathlib import Path

from dispersed_client import Dispersed, DispersedError
from workflow import dispatch, read_json, retry_or_complete, stop_recorded


@contextmanager
def controller_lock(root):
    import msvcrt

    processing = root / "processing"
    processing.mkdir(exist_ok=True)
    with (processing / ".dispersed-controller.lock").open("a+b") as stream:
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise DispersedError("The Dispersed launcher is already running. Use Ctrl+C in that window to stop it.") from None
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def client():
    public = os.environ.get("DISPERSED_PUBLIC_KEY")
    secret = os.environ.get("DISPERSED_SECRET_KEY")
    if not public or not secret:
        raise DispersedError("Run the launcher with -Setup to save your Dispersed API credentials.")
    return Dispersed(public, secret)


def main(adapter):
    parser = argparse.ArgumentParser(description=f"Dispersed cloud launch for the {adapter.NAME} inbox.")
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--settings", required=True, type=Path)
    parser.add_argument("--max-minutes", type=int)
    parser.add_argument("--only", help="Process one exact filename from the inbox.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--prepare", action="store_true")
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--stop", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    inbox = root / "inbox"
    for name in ("inbox", "output", "completed", "processing"):
        folder = root / name
        folder.mkdir(exist_ok=True)
        if adapter.is_link(folder):
            raise ValueError(f"{name} must be a folder inside the toolkit, without redirection.")

    if args.prepare:
        adapter.payload_files({})
        print("Toolkit files verified and folders are ready. No job submitted.", flush=True)
        return

    if args.check:
        client().request("GET", "/v1/users/me")
        print("Dispersed API credentials verified. No job submitted.", flush=True)
        return
    if args.stop:
        with controller_lock(root):
            stop_launcher(root, inbox, adapter.NAME)
        return

    items = adapter.inputs(inbox)
    if args.only:
        items = [source for source in items if source.relative_to(inbox).as_posix() == args.only]
        if len(items) != 1:
            raise ValueError(f"Expected exactly one inbox image named {args.only}.")
    if not items:
        print(f"No supported images in {inbox}", flush=True)
        return
    settings = read_json(args.settings) if args.settings.is_file() else {}
    rate = float(settings.get("rate_limit_eur_per_hour", 0.20))
    minutes = args.max_minutes if args.max_minutes is not None else int(settings.get("max_minutes", 90))
    if not math.isfinite(rate) or rate <= 0 or not 1 <= minutes <= 90:
        raise ValueError("Set a positive hourly ceiling and a controller window between 1 and 90 minutes.")
    if args.preview:
        adapter.payload_files(settings)
        for number, source in enumerate(items, 1):
            adapter.manifest_entry(number, source.relative_to(inbox), source)
            print(source.relative_to(inbox), flush=True)
        print(f"{len(items)} images  |  {getattr(adapter, 'PREVIEW', adapter.NAME)}  |  "
              f"EUR {rate:.2f}/hour ceiling  |  {minutes} min controller window", flush=True)
        print("Preview complete. No job submitted.", flush=True)
        return
    with controller_lock(root):
        dispatch(client(), adapter, root, settings, items, rate, minutes)


def stop_launcher(root, inbox, name):
    active = root / "processing" / ".dispersed-active.json"
    if not active.exists():
        print("There is no recorded active Dispersed job.", flush=True)
        return
    journal = read_json(active)
    stop_recorded(client(), journal, f"Stopped from the {name} hot-folder")
    session = Path(journal["session"]).resolve()
    if session.parent != (root / "processing").resolve() or not session.name.startswith("dispersed-"):
        raise ValueError("The journal points outside the pipeline processing folder.")
    manifest = session / "input-manifest.json"
    recovered = session / "recovered.json"
    if manifest.exists():
        retry_or_complete(session, read_json(manifest), read_json(recovered) if recovered.exists() else {},
                          inbox, root / "completed" / session.name)
    (session / "inputs.tar.gz").unlink(missing_ok=True)
    active.unlink(missing_ok=True)
    print("Worker shutdown verified. Retryable inputs are back in the inbox.", flush=True)


def launch(adapter):
    try:
        main(adapter)
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        sys.exit(130)
    except Exception as error:
        print(f"Dispersed: {error}", file=sys.stderr)
        sys.exit(1)
