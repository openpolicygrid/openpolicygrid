"""Check local terminal-preview prerequisites without starting a room."""
import argparse
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import socket
from socketserver import TCPServer
import stat
import sys
from threading import Thread

from .evidence_verify import _open_directory, _Problem

SCHEMA = "opg.preview-doctor.v1"
_BODY = b"preview-loopback-ok\n"
_PATH = "/preview-probe"


def _check(status, reason=None):
    return {"status": status, **({"reason": reason} if reason is not None else {})}


class _Handler(BaseHTTPRequestHandler):
    timeout = .35

    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path != _PATH:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(_BODY)))
        self.end_headers()
        self.wfile.write(_BODY)


class _LoopbackServer(HTTPServer):
    def server_bind(self):
        # HTTPServer.server_bind normally resolves a machine name. This probe
        # needs neither forward nor reverse lookup.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address

    def handle_error(self, *_):
        pass


class _LoopbackConnection(HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(("127.0.0.1", self.port))


def _probe_loopback():
    try:
        server = _LoopbackServer(("127.0.0.1", 0), _Handler)
    except (OSError, RuntimeError):
        return _check("fail", "loopback_bind_failed"), _check("not_tested", "loopback_bind_failed")
    result = _check("fail", "loopback_http_failed")
    with server:
        server.timeout = .55
        worker = Thread(target=server.handle_request, daemon=True)
        try:
            worker.start()
        except RuntimeError:
            return _check("pass"), result
        client = _LoopbackConnection("127.0.0.1", server.server_port, timeout=.55)
        try:
            client.request("GET", _PATH)
            with client.getresponse() as response:
                if (response.status == 200 and response.length == len(_BODY)
                        and response.read(len(_BODY) + 1) == _BODY):
                    result = _check("pass")
        except (OSError, HTTPException):
            pass
        finally:
            client.close()
            # The one-shot handler's accept and connection reads are bounded.
            worker.join(timeout=1.2)
        if worker.is_alive():
            result = _check("fail", "loopback_http_did_not_close")
    return _check("pass"), result


def _probe_process_pipe():
    if os.name != "posix" or not all(hasattr(os, member) for member in ("kill", "pipe", "getpid")):
        return _check("fail", "posix_process_or_pipe_unavailable")
    descriptors = []
    try:
        os.kill(os.getpid(), 0)  # Check the API without sending a signal.
        read_fd, write_fd = os.pipe()
        descriptors.extend((read_fd, write_fd))
        if os.write(write_fd, b"x") != 1 or os.read(read_fd, 1) != b"x":
            return _check("fail", "posix_process_or_pipe_failed")
        return _check("pass")
    except (OSError, NotImplementedError):
        return _check("fail", "posix_process_or_pipe_failed")
    finally:
        for fd in descriptors:
            os.close(fd)


def _test_scratch(parent, excluded):
    for _ in range(4):
        name = ".opg-preview-" + secrets.token_hex(12)
        if name == excluded:
            continue
        try:
            os.mkdir(name, mode=0o700, dir_fd=parent)
        except FileExistsError:
            continue
        except (OSError, NotImplementedError):
            return _check("fail", "private_scratch_create_failed")
        break
    else:
        return _check("fail", "private_scratch_create_failed")

    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        private = (stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700
                   and info.st_uid == os.geteuid())
        result = _check("pass") if private else _check("fail", "scratch_not_owner_private")
    except OSError:
        result = _check("fail", "private_scratch_check_failed")
    finally:
        try:
            os.rmdir(name, dir_fd=parent)
        except OSError:
            result = _check("fail", "private_scratch_cleanup_failed")
    return result


def _probe_destination(output):
    try:
        output = Path(output).absolute()
        if not output.name or output.name in (".", ".."):
            raise ValueError
        parent = _open_directory(output.parent)
    except (_Problem, OSError, TypeError, ValueError):
        return _check("fail", "output_parent_unavailable_or_unsafe"), _check(
            "not_tested", "output_parent_unavailable_or_unsafe"
        )
    try:
        try:
            os.stat(output.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            selected = _check("pass")
        except OSError:
            selected = _check("fail", "selected_output_could_not_be_checked")
        else:
            selected = _check("fail", "selected_output_already_exists")
        return _test_scratch(parent, output.name), selected
    finally:
        os.close(parent)


def preview_doctor(output):
    """Return a sanitized report; never touch the chosen output entry."""
    version = _check("pass") if sys.version_info >= (3, 10) else _check(
        "fail", "python_3_10_or_newer_required"
    )
    process = _probe_process_pipe()
    bind, http = _probe_loopback()
    parent, selected = _probe_destination(output)
    checks = {
        "python_3_10_or_newer": version,
        "posix_process_and_pipe": process,
        "ephemeral_loopback_bind": bind,
        "local_http_round_trip": http,
        "private_output_parent_scratch": parent,
        "selected_output_path_new": selected,
    }
    return {
        "schema": SCHEMA,
        "status": ("ready_for_local_preview" if all(
            check["status"] == "pass" for check in checks.values()
        ) else "prerequisites_failed"),
        "checks": checks,
        "untested": {
            "controller": "not_tested",
            "human_input": "not_tested",
            "browser": "not_tested",
            "carla": "not_tested",
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="future new preview output directory")
    args = parser.parse_args(argv)
    report = preview_doctor(args.output)
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
    return 0 if report["status"] == "ready_for_local_preview" else 1


if __name__ == "__main__":
    raise SystemExit(main())
