"""Starting AQDA: a second start, and the page the browser gets."""

import http.server
import json
import socket
import threading
from pathlib import Path

import httpx
import pytest

import aqda.app as app_module
from aqda import __version__
from aqda.__main__ import build_parser, main, running_aqda, second_start, take_port


# The first AQDA has the port before it prepares its database, so that a second one does not
# work on the same database at the same time.
def test_only_one_program_gets_the_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as other:
        other.bind(("127.0.0.1", 0))
        port = other.getsockname()[1]
    first = take_port(port)
    assert first is not None and take_port(port) is None
    first.close()
    assert running_aqda(port) is None
    again = take_port(port)
    assert again is not None
    again.close()


@pytest.mark.parametrize("typed", ["0", "-1", "70000", "http"])
def test_a_port_that_is_none_is_refused(typed, capsys):
    with pytest.raises(SystemExit):
        build_parser().parse_args([f"--port={typed}"])
    assert "from 1 to 65535" in capsys.readouterr().err


# Ctrl+C is an ordinary way to close AQDA: the terminal says so, without technical lines.
def test_ctrl_c_ends_quietly(monkeypatch, capsys):
    def interrupted(server, sockets):
        server.started = True
        sockets[0].close()
        raise KeyboardInterrupt

    monkeypatch.setattr("uvicorn.Server.run", interrupted)
    monkeypatch.setattr(app_module.app.state, "uvicorn_server", None, raising=False)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    monkeypatch.setattr("sys.argv", ["aqda", "--no-browser", f"--port={port}"])
    main()
    assert "AQDA is closed." in capsys.readouterr().out


# Whatever another program answers at the port, it is not taken for an AQDA.
def test_only_an_aqda_is_taken_for_one():
    answers = [["db_file"], "db_file", {"db_file": None}, {"db_file": "x"}, {"path": 1, "db_file": "x"}]
    aqda = {"path": "/data", "db_file": "/data/aqda.db", "version": __version__}

    class Program(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(answers.pop(0)).encode())

        def log_message(self, *_):
            pass

    with http.server.HTTPServer(("127.0.0.1", 0), Program) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        while answers:
            assert running_aqda(port) is None
        answers.append(aqda)
        assert running_aqda(port) == aqda
        server.shutdown()


# Started twice, AQDA shows the one that runs already; anything else at the port is named.
def test_what_a_second_start_says(tmp_path):
    here = {"path": str(tmp_path), "db_file": "x", "version": __version__}
    message, show = second_start(8765, here, tmp_path)
    assert show and message == "AQDA is running already at http://127.0.0.1:8765"

    # Updated while the previous version was still running (which may not tell its version).
    for older, named in (({**here, "version": "0.9.0"}, "0.9.0"), (
        {"path": str(tmp_path), "db_file": "x"}, "an older version"
    )):
        message, show = second_start(8765, older, tmp_path)
        assert show and named in message and __version__ in message and "Close AQDA" in message

    message, show = second_start(8765, here, tmp_path / "elsewhere")
    assert not show and str(tmp_path) in message and "--port 8766" in message
    message, show = second_start(8765, None, tmp_path)
    assert not show and "wait for it" in message and "--port 8766" in message


# The page names the interface's files, which change with every version: a page kept by the
# browser would go on showing the previous version after an update.
@pytest.mark.asyncio
@pytest.mark.skipif(
    not (Path(app_module.__file__).parent / "frontend" / "dist").exists(),
    reason="the interface is not built",
)
async def test_the_browser_asks_for_the_page_each_time():
    transport = httpx.ASGITransport(app=app_module.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as client:
        for path in ("/", "/project/3", "/settings", "/index.html"):
            answer = await client.get(path)
            assert answer.status_code == 200 and "<html" in answer.text
            assert answer.headers["cache-control"] == "no-cache"
