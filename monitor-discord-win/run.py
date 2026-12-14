#!/usr/bin/env python3
"""
Supervisor for Claude娘: keeps monitor.py and worker_runner.py running.
Manual start only (no autostart):

  python run.py                 start monitor + restricted guest runner
  python run.py --owner-runner  ...and also an owner worker in the background
  python run.py stop       stop supervisor, monitor and runner
  python run.py status     show what is running

Restarts a child that exits (with backoff) and the monitor if its gateway
heartbeat goes stale for 150 s.
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "state")
PIDS = {n: os.path.join(STATE, n + ".pid") for n in ("supervisor", "monitor", "runner", "runner_guest")}
HB = os.path.join(STATE, "monitor.heartbeat")
STALE = 150
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def alive(pid):
    r = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH"], capture_output=True, text=True)
    return str(pid) in r.stdout


def read_pid(name):
    try:
        return int(open(PIDS[name]).read().strip())
    except Exception:
        return None


def kill(pid):
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)


def stop_all(skip_self=True):
    for name in ("supervisor", "runner", "runner_guest", "monitor"):
        pid = read_pid(name)
        if pid and not (skip_self and pid == os.getpid()) and alive(pid):
            kill(pid)
            print("stopped", name, pid)
        if name != "supervisor" or not skip_self:
            try:
                os.remove(PIDS[name])
            except OSError:
                pass


def status():
    for name in PIDS:
        pid = read_pid(name)
        print("%-10s %s" % (name, "running pid %s" % pid if pid and alive(pid) else "not running"))
    try:
        print("heartbeat age: %ds" % (time.time() - float(open(HB).read())))
    except Exception:
        print("heartbeat: none")


def spawn(script):
    script, *extra = script.split()
    out = open(os.path.join(STATE, script.replace(".py", ".out") if not extra else "runner_guest.out"), "a", encoding="utf-8")
    return subprocess.Popen([sys.executable, os.path.join(HERE, script), *extra], cwd=HERE,
                            stdout=out, stderr=subprocess.STDOUT, creationflags=NOWIN)


def main():
    os.makedirs(STATE, exist_ok=True)
    stop_all()
    open(PIDS["supervisor"], "w").write(str(os.getpid()))
    # monitor + the restricted guest runner (non-owner messages). The owner's
    # messages are handled by the desktop worker session; add --owner-runner
    # to also run the owner worker in the background instead.
    scripts = {"monitor": "monitor.py", "runner_guest": "worker_runner.py --guest"}
    if "--owner-runner" in sys.argv:
        scripts["runner"] = "worker_runner.py"
    procs, last_start, backoff = {}, {}, {"monitor": 2, "runner": 2}
    print("supervisor", os.getpid(), "started", flush=True)
    while True:
        for name, script in scripts.items():
            p = procs.get(name)
            exited = p is not None and p.poll() is not None
            stale = False
            if name == "monitor" and p is not None and not exited \
                    and time.time() - last_start[name] > STALE:
                try:
                    stale = time.time() - float(open(HB).read()) > STALE
                except Exception:
                    stale = True
            if p is not None and not exited and not stale:
                if time.time() - last_start[name] > 120:
                    backoff[name] = 2  # healthy for 2 min: reset backoff
                continue
            if stale:
                kill(p.pid)
                print(time.strftime("%H:%M:%S"), name, "heartbeat stale; restarting", flush=True)
            if p is not None and time.time() - last_start[name] < backoff[name]:
                continue
            if p is not None:
                backoff[name] = min(backoff[name] * 2, 60)
            procs[name] = spawn(script)
            last_start[name] = time.time()
            open(PIDS[name], "w").write(str(procs[name].pid))
            print(time.strftime("%H:%M:%S"), "started", name, procs[name].pid, flush=True)
        time.sleep(3)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "start"
    if cmd == "stop":
        stop_all(skip_self=False)
    elif cmd == "status":
        status()
    else:
        try:
            main()
        except KeyboardInterrupt:
            pass
