# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Explicit local tracing for OpenCode 2. Run from the installed project's root."""

import logging
import argparse
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import time

from auditlib.archive import begin, check, observe, reconcile
from auditlib.store import HOOK, STATE, install, load, register, release, run_path


def output(value):
    sys.stdout.writelines([str(value), "\n"])


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="action", required=True)
    sub.add_parser(
        "enable", help="install the opt-in OpenCode listener in this project"
    )
    sub.add_parser(
        "disable",
        help="remove the managed listener and active bindings, retain archives",
    )
    sub.add_parser(
        "status", help="show listener installation and last health observation"
    )
    for cmd, help_text in (
        ("run", "start one audited opencode run, pass host arguments after --"),
        ("tui", "start an interactive OpenCode session and archive when it exits"),
        ("bind", "bind a dedicated root before an interactive session"),
        ("archive", "reconcile saved history and close the selected live binding"),
        (
            "reconcile",
            "recover original /audit messages without capturing current project files",
        ),
        ("check", "verify the last archive without starting OpenCode"),
        ("observe", "receive metadata from the native listener"),
        ("record", "record a scoped OpenCode prompt event batch"),
    ):
        p = sub.add_parser(cmd, help=help_text)
        p.add_argument("--operator", type=Path, required=True, help="ops/<operator>")
        if cmd == "reconcile":
            p.add_argument(
                "--run", required=True, help="original /audit trigger message ID"
            )
            continue
        p.add_argument(
            "--session",
            required=cmd not in ("run", "bind", "tui", "check"),
            help="dedicated root session ID",
        )
        p.add_argument("--run", help="logical run ID, defaults to first root ID")
        if cmd == "run":
            p.add_argument("host_args", nargs=argparse.REMAINDER)
        if cmd == "record":
            p.add_argument("--settle", action="store_true")
            p.add_argument("--recover", action="store_true", help=argparse.SUPPRESS)
    return cli


def checkpoint_session(folder, session, last):
    try:
        # A missing event or failed listener must not suppress file checkpoints.
        if time.monotonic() - last >= 30:
            last = time.monotonic()
            reconcile(folder, final=False)
        else:
            observe(folder, session, [])
    except Exception as exc:
        logging.warning(
            f"audit checkpoint failed ({type(exc).__name__}), will retry",
        )
    return last


def wait_for_host(proc, folder, args):
    last = time.monotonic()
    while True:
        try:
            result = proc.wait(timeout=3)

        except subprocess.TimeoutExpired:
            last = checkpoint_session(folder, args.session, last)
        else:
            return 128 - result if result < 0 else result


def start_host(args, folder, mask):
    # Use a private server so CLI exit waits for the project listener's cleanup.
    command = ["opencode"]
    if args.action == "run":
        command.extend(["run", "--format", "json"])
    command.extend(["--standalone", "--session", args.session])
    proc = subprocess.Popen(command + getattr(args, "host_args", []), umask=mask)
    old = {}

    def forward(signum, _frame):
        if proc.poll() is None:
            proc.send_signal(signum)

    try:
        for signum in (signal.SIGTERM, signal.SIGINT):
            old[signum] = signal.signal(signum, forward)
        return wait_for_host(proc, folder, args)

    finally:
        for signum, handler in old.items():
            signal.signal(signum, handler)


def check_host_args(cmd, args, cli):
    if cmd == "run":
        if not args.host_args or args.host_args.pop(0) != "--" or not args.host_args:
            cli.error("pass opencode run arguments after --")
        if any(
            a.split("=")[0]
            in {
                "--session",
                "--format",
                "--continue",
                "--fork",
                "--server",
                "--worktree",
                "--standalone",
            }
            or a.startswith(("-s", "-c", "-w"))
            for a in args.host_args
        ):
            cli.error(
                "use --session before -- and keep the audited project and output format"
            )


def session_folder(cmd, args, cli):
    if cmd == "check" and not args.session:
        if not args.run:
            cli.error("check needs --run or --session")
        folder = run_path(args.operator, args.run)
    else:
        if not args.session:
            args.session = "ses_" + secrets.token_hex(13)
        folder = register(args.operator, args.run, args.session, cmd)
    return folder


def run_session(folder, args, cmd, mask):
    logging.warning(f"[audit] {folder}  --session {args.session}")
    try:
        begin(
            folder, args.session, expect_live=cmd in ("run", "tui") and HOOK.is_file()
        )
    except Exception:
        release(args.session)
        raise
    if cmd == "bind":
        output(args.session)
        return 0
    code = None
    try:
        if cmd in ("run", "tui"):
            try:
                code = start_host(args, folder, mask)
            except OSError:
                code = 127
                logging.warning("could not launch opencode")
        try:
            coverage = reconcile(folder, exit_code=code)
            logging.warning(f"[audit] {coverage['status']}  {folder}/REVIEW.md")
            if cmd == "archive" and coverage["status"] != "complete":
                return 3
        except Exception as exc:
            if cmd == "archive":
                raise
            logging.warning(
                f"[audit] finalization failed ({type(exc).__name__}), retry archive",
            )
        return code or 0
    finally:
        release(args.session)


def handle_record(cmd, args, folder):
    if cmd == "record":
        begin(folder, args.session, expect_live=True, start_message=args.run)
        observe(folder, args.session, json.load(sys.stdin))
        if args.settle:
            reconcile(folder)
        return 0
    if cmd == "observe":
        observe(folder, args.session, json.load(sys.stdin))
        return 0
    if cmd != "check":
        raise ValueError(f"unsupported audit command: {cmd}")
    coverage = check(folder)
    output(json.dumps(coverage))
    return 0 if coverage["status"] == "complete" else 3


def main():
    cli = parser()
    args = cli.parse_args()
    mask = os.umask(0o077)
    cmd = args.action
    if cmd in ("enable", "disable"):
        install(cmd == "enable")
    if cmd in ("status", "enable", "disable"):
        output(
            json.dumps(
                {
                    "installed": HOOK.is_file(),
                    "last_observation": load(STATE / "health.json"),
                }
            )
        )
        return 0
    if cmd == "record" and not args.run:
        cli.error("record requires a trigger message")
    if cmd == "record" and args.recover:
        reconcile(
            run_path(args.operator, args.run),
            history_only=True,
            recovery=(args.session, json.load(sys.stdin)),
        )
        return 0
    check_host_args(cmd, args, cli)

    if cmd == "reconcile":
        coverage = reconcile(run_path(args.operator, args.run), history_only=True)
        output(json.dumps(coverage))
        return 0 if coverage["status"] == "complete" else 3
    folder = session_folder(cmd, args, cli)

    if cmd in ("record", "observe", "check"):
        return handle_record(cmd, args, folder)

    return run_session(folder, args, cmd, mask)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (
        ValueError,
        KeyError,
        TypeError,
        OSError,
        subprocess.SubprocessError,
    ) as error:
        sys.exit(f"audit error: {error}")
