"""Entry point for running AQDA as a module or via the console script."""

import argparse
import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

from aqda import __version__

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


# A port as typed on the command line.
def port_number(text: str) -> int:
    if not text.isdecimal() or not 1 <= int(text) <= 65535:
        raise argparse.ArgumentTypeError(f"{text} is not a port (a number from 1 to 65535)")
    return int(text)


# Build the argument parser for the `aqda` console script.
def build_parser():
    parser = argparse.ArgumentParser(
        prog="aqda",
        description="AQDA — Augmented Qualitative Data Analysis. "
        "Starts the local web app and opens it in your browser.",
    )
    parser.add_argument("--version", action="version", version=f"aqda {__version__}")
    parser.add_argument(
        "--port", type=port_number, default=DEFAULT_PORT,
        help=f"Port to bind (default: {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--no-browser", action="store_true", help="Do not open a browser window on startup"
    )
    return parser


# Take the port for this AQDA; None if it cannot be had. A second start finds it taken from
# here on, also while this one still prepares its database.
def take_port(port: int) -> socket.socket | None:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if os.name == "posix":
        # As servers do: a port that was closed a moment ago counts as free.
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listener.bind((DEFAULT_HOST, port))
        listener.listen()
    except OSError:
        listener.close()
        return None
    return listener


# The AQDA that answers at a port: its data folder and version; None if none answers.
def running_aqda(port: int) -> dict | None:
    import httpx

    try:
        # Never through a proxy set up for the web. An AQDA that is just starting answers
        # once it is ready.
        answer = httpx.get(
            f"http://{DEFAULT_HOST}:{port}/api/settings/data-dir", timeout=20, trust_env=False
        ).json()
        return answer if answer["db_file"] and isinstance(answer["path"], str) else None
    except Exception:
        return None  # no answer, or the answer of another program


# What to do when the port is taken: the message to show, and whether the AQDA running there
# is the one that was meant, so that its page can simply be opened.
def second_start(port: int, running: dict | None, data_dir: Path) -> tuple[str, bool]:
    other_port = f"aqda --port {port + 1 if port < 65535 else port - 1}"
    if running is None:
        return (
            f"AQDA cannot start: port {port} is taken on this computer.\n"
            "  If you started AQDA a moment ago, wait for it: after an update it can take a while\n"
            "  to prepare a large database. If another program uses the port, start AQDA with:\n"
            f"  {other_port}"
        ), False
    if Path(running["path"]).resolve() != data_dir.resolve():
        return (
            f"An AQDA with another data folder ({running['path']}) is running already.\n"
            f"  To run this one beside it, start it with: {other_port}"
        ), False
    if running.get("version") != __version__:
        version = running.get("version") or "an older version"
        return (
            f"AQDA is running already, but as {version}; {__version__} is installed.\n"
            "  Click “Close AQDA” in its window, then start AQDA again."
        ), True
    return f"AQDA is running already at http://{DEFAULT_HOST}:{port}", True


def main():
    args = build_parser().parse_args()
    address = f"http://{DEFAULT_HOST}:{args.port}"
    # A browser may have kept the page of an AQDA before 0.11 and would show it after an update.
    # It has none for an address with the new version in it, so it asks for the page.
    page = f"{address}/?v={__version__}"

    # First of all: a second AQDA must not prepare the database or sync shared projects and
    # only then find that it cannot start.
    listener = take_port(args.port)
    if listener is None:
        from aqda.db import DATA_DIR

        message, show = second_start(args.port, running_aqda(args.port), DATA_DIR)
        print(f"\n  {message}\n")
        if show and not args.no_browser:
            webbrowser.open(page)
        sys.exit(0 if show else 1)

    print("\n  Starting AQDA…", flush=True)
    import uvicorn

    from aqda.app import app

    # Always bound to the loopback interface: the database has no login, and the
    # request middleware only accepts localhost Host headers anyway.
    config = uvicorn.Config(app, host=DEFAULT_HOST, port=args.port, log_level="warning")
    server = uvicorn.Server(config)
    app.state.uvicorn_server = server

    # Say where AQDA runs, and open the browser, once the server answers. Starting can take
    # longer than usual (a migration, a backup, preparing a large database once); a browser
    # opened after a fixed delay would then show "cannot connect". Not at all if the server
    # never starts.
    def announce():
        while not server.started:
            if server.should_exit or not serving.is_alive():
                return
            time.sleep(0.1)
        print(f"  AQDA is running at {address}\n", flush=True)
        if not args.no_browser:
            webbrowser.open(page)

    serving = threading.current_thread()
    threading.Thread(target=announce, daemon=True).start()
    try:
        server.run(sockets=[listener])
    except KeyboardInterrupt:
        pass  # Ctrl+C. By now uvicorn has ended everything in good order and only passes it on.
    if server.started:
        print("  AQDA is closed.\n", flush=True)


if __name__ == "__main__":
    main()
