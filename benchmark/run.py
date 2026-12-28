#!/usr/bin/env python3
"""Benchmark a model on the 22 office tasks in BENCHMARK.md.

    python3 benchmark/run.py deepseek/deepseek-v4.1-flash-1214 --runs 2

Uses its own LibreOffice profile on a hidden display, so your own LibreOffice is not touched.
See benchmark/README.md.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
PY = "/usr/bin/python3"  # the system Python: the one that has LibreOffice's uno module
HALVES = {"calc": "scenarios.py", "writer": "writer_scenarios.py"}
TIMEOUT = 1900  # seconds for one half of one run

READY = """
import sys, uno
l = uno.getComponentContext()
r = l.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver', l)
c = r.resolve('uno:pipe,name=%s;urp;StarOffice.ComponentContext' % sys.argv[1])
c.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop', c).getComponents()
"""


def api_key() -> str:
    if os.environ.get("OPENROUTER_API_KEY"):
        return os.environ["OPENROUTER_API_KEY"]
    env = REPO / "gateway" / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if line.startswith("OPENROUTER_API_KEY="):
                key = line.split("=", 1)[1].split("#")[0].strip().strip("\"'")
                if key and not key.startswith("replace-"):
                    return key
    sys.exit("No OpenRouter key. Set OPENROUTER_API_KEY or put it in gateway/.env.")


def check_tools() -> None:
    missing = [t for t in ("soffice", "unopkg", "Xvfb") if not shutil.which(t, path="/usr/bin:/bin")]
    if subprocess.run([PY, "-c", "import uno"], capture_output=True).returncode:
        missing.append("python3-uno")
    if missing:
        sys.exit("Missing: " + ", ".join(missing) + "\nOn Ubuntu they come from the packages "
                 "libreoffice, python3-uno and xvfb.")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def listening(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def stop(proc: subprocess.Popen | None) -> None:
    """Stop a process we started, with its children (each has its own process group)."""
    if proc is None:
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            break
        time.sleep(1)
    proc.wait()


class Lane:
    """One LibreOffice instance with its own profile, files and port, running one half of the tasks."""

    def __init__(self, half: str, work: Path, results: Path, env: dict, display: str, proxy: int, only: list[str]):
        self.half, self.results, self.only = half, results, only
        self.dir = work / half
        self.port = free_port()
        self.env = env | {"LANE_PORT": str(self.port)}
        self.display = display
        self.office: subprocess.Popen | None = None
        self.error = ""
        self.dir.mkdir()
        for name in ("harness.py", "make_csv.py", *HALVES.values()):
            shutil.copy(HERE / name, self.dir)
        shutil.copytree(work / "profile", self.dir / "loprofile")
        docs = self.dir / "docs"
        docs.mkdir()
        for doc in (REPO / "samples").glob("*.docx"):
            shutil.copy(doc, docs)
        subprocess.run([PY, "make_csv.py"], cwd=self.dir, env=self.env, check=True, capture_output=True)
        gw, model = f"http://127.0.0.1:{proxy}", env["CS_MODEL"]
        (self.dir / "loprofile/user/config").mkdir(parents=True, exist_ok=True)
        (self.dir / "loprofile/user/config/writeragent.json").write_text(json.dumps({
            "endpoint": gw, "text_model": model, "model": model, "api_keys_by_endpoint": {gw: "unused"},
            "request_timeout": 300, "enable_agent_log": False, "mcp.mcp_enabled": True, "mcp.mcp_port": self.port}))

    def start_office(self) -> None:
        stop(self.office)
        profile, pipe = self.dir / "loprofile", f"cs_{self.port}"
        (profile / "user/.lock").unlink(missing_ok=True)
        with open(self.dir / "soffice.log", "w") as log:
            self.office = subprocess.Popen(
                ["soffice", "--norestore", "--nologo", f"-env:UserInstallation=file://{profile}",
                 f"--accept=pipe,name={pipe};urp;", "--calc"],
                env=self.env | {"DISPLAY": self.display, "SAL_USE_VCLPLUGIN": "gen"},
                stdout=log, stderr=log, start_new_session=True)
        for _ in range(60):
            if listening(self.port) and not subprocess.run(
                    [PY, "-c", READY, pipe], env=self.env, capture_output=True, timeout=30).returncode:
                return
            time.sleep(1)
        raise RuntimeError(f"LibreOffice did not start; see {self.dir / 'soffice.log'}")

    def run(self, runs: int) -> None:
        try:
            for i in range(1, runs + 1):
                self.start_office()
                out = self.results / f"run{i}_{self.half}.json"
                with open(self.results / f"run{i}_{self.half}.log", "w") as log:
                    code = subprocess.run([PY, "-u", HALVES[self.half], *self.only], cwd=self.dir, timeout=TIMEOUT,
                                          env=self.env | {"BENCH_OUT": str(out)}, stdout=log, stderr=log).returncode
                if code:
                    raise RuntimeError(f"run {i} stopped early; see {log.name}")
                rows = json.loads(out.read_text()) if out.exists() else []
                print(f"  {self.half} run {i}: {sum(r['pass'] for r in rows)}/{len(rows)}", flush=True)
        except Exception as exc:
            self.error = f"{self.half}: {exc}"
        finally:
            stop(self.office)


def summary(model: str, effort: str, results: Path, runs: int) -> str:
    lines = [f"# {model}", "", f"Reasoning: {effort or 'default'}. Finished {dt.datetime.now():%Y-%m-%d %H:%M}.", "",
             "| Run | Passed | Calc | Writer | Cost | Time | Tool errors |", "| --- | --- | --- | --- | --- | --- | --- |"]
    failed = []
    for i in range(1, runs + 1):
        half = {}
        for h in HALVES:
            f = results / f"run{i}_{h}.json"
            half[h] = json.loads(f.read_text()) if f.exists() else []
        rows = half["calc"] + half["writer"]
        score = {h: f"{sum(r['pass'] for r in v)}/{len(v)}" for h, v in half.items()}
        lines.append(f"| {i} | **{sum(r['pass'] for r in rows)}**/{len(rows)} | {score['calc']} | {score['writer']} | "
                     f"${sum(r.get('cost', 0) for r in rows):.2f} | {sum(r['total_s'] for r in rows) / 60:.1f} min | "
                     f"{sum(r['tool_errors'] for r in rows)} |")
        for h, v in half.items():
            for r in v:
                if not r["pass"]:
                    why = ", ".join(k for k, ok in r["checks"].items() if ok is not True)
                    failed.append(f"- Run {i}, {h.capitalize()}: {r['name']} ({why})")
    return "\n".join(lines + ["", "Failed:" if failed else "Nothing failed.", *failed]) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="Benchmark an OpenRouter model on the 22 office tasks.")
    ap.add_argument("model", help="OpenRouter model id, e.g. mistralai/mistral-5-nano")
    ap.add_argument("--runs", type=int, default=1, help="how many times to run the tasks (default 1)")
    ap.add_argument("--effort", default="", choices=["", "low", "medium", "high"],
                    help="reasoning effort; the gateway sends 'low' for DeepSeek (default: not sent)")
    ap.add_argument("--half", choices=list(HALVES), help="only the Calc or only the Writer tasks")
    ap.add_argument("--only", action="append", default=[], metavar="TASK", help="only this task; needs --half")
    args = ap.parse_args()
    if args.only and not args.half:
        ap.error("--only needs --half calc or --half writer")

    check_tools()
    env = {k: v for k, v in os.environ.items()
           if k not in ("PYTHONHOME", "PYTHONPATH", "CONDA_PREFIX", "WAYLAND_DISPLAY")}
    env |= {"PATH": "/usr/bin:/bin", "OPENROUTER_API_KEY": api_key(), "CS_MODEL": args.model, "EFFORT": args.effort}

    stamp = f"{args.model.replace('/', '_').replace(':', '_')}-{dt.datetime.now():%Y%m%d-%H%M%S}"
    work, results = HERE / "work" / stamp, HERE / "results" / stamp
    work.mkdir(parents=True)
    results.mkdir(parents=True)
    xvfb = proxy = None
    lanes: list[Lane] = []
    ok = False
    try:
        print("Preparing the extension and a separate LibreOffice profile", flush=True)
        sys.path.insert(0, str(REPO / "gateway"))
        import packager

        port = free_port()
        oxt = work / "LibreThinkerAgent.oxt"
        oxt.write_bytes(packager.build_oxt(str(REPO / "vendor/WriterAgent.oxt"), f"http://127.0.0.1:{port}", args.model))
        with zipfile.ZipFile(oxt) as z:
            z.extractall(work / "built")
        inst = subprocess.run(["unopkg", "add", "-f", f"-env:UserInstallation=file://{work / 'profile'}", str(oxt)],
                              env=env, capture_output=True, text=True)
        if inst.returncode:
            sys.exit("Could not install the extension:\n" + inst.stdout + inst.stderr)

        read_fd, write_fd = os.pipe()  # Xvfb picks a free display and reports its number here
        xvfb = subprocess.Popen(["Xvfb", "-displayfd", str(write_fd), "-screen", "0", "1600x1000x24", "-nolisten", "tcp"],
                                env=env, pass_fds=[write_fd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True)
        os.close(write_fd)
        with os.fdopen(read_fd) as f:
            number = f.readline().strip()
        if not number:
            sys.exit("Xvfb did not start.")
        proxy = subprocess.Popen([PY, str(HERE / "proxy.py"), str(port)], env=env, start_new_session=True,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        for half in [args.half] if args.half else HALVES:
            lanes.append(Lane(half, work, results, env, f":{number}", port, args.only))
        print(f"Running {args.model}. Logs: {results}", flush=True)
        threads = [threading.Thread(target=lane.run, args=(args.runs,)) for lane in lanes]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        errors = [lane.error for lane in lanes if lane.error]
        text = summary(args.model, args.effort, results, args.runs)
        (results / "summary.md").write_text(text)
        print("\n" + text)
        for e in errors:
            print("INCOMPLETE:", e)
        ok = not errors
    finally:
        for lane in lanes:
            stop(lane.office)
        stop(proxy)
        stop(xvfb)
        if ok:
            shutil.rmtree(work, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
