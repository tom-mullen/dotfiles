"""An isolated world for the tests: a fake home with its own tmux servers, a
fake `claude`, and a fake `ssh` whose "remote" is a second fake home.

Three tmux servers: "in" has the real .tmux.conf, "out" is the screen that
shows it (so that the tests can press keys and read the screen), and the
remote one. Nothing here touches the tmux, the agents or the hosts of the user.
"""
import importlib.machinery
import importlib.util
import atexit
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = Path(os.environ.get("AGENTS_SCRIPT", REPO / "bin/bin/agents"))
WRAPPER = REPO / "bin/bin/op-agent"
CONF = REPO / "tmux/.tmux.conf"
REMOTE = "box"
TMUX = shutil.which("tmux")
DAY = 86400

FAKE_CLAUDE = """#!/usr/bin/env python3
import json, os, re, sys, time, uuid
args, home, cwd = sys.argv[1:], os.environ["HOME"], os.getcwd()
session = args[args.index("--resume") + 1] if "--resume" in args else str(uuid.uuid4())
project = f"{home}/.claude/projects/" + re.sub(r"[^A-Za-z0-9]", "-", cwd)
os.makedirs(project, exist_ok=True)
with open(f"{project}/{session}.jsonl", "a") as f:
    f.write(json.dumps({"cwd": cwd}, separators=(",", ":")) + "\\n")
os.makedirs(f"{home}/.claude/sessions", exist_ok=True)
with open(f"{home}/.claude/sessions/{os.getpid()}.json", "w") as f:
    json.dump({"pid": os.getpid(), "sessionId": session, "startedAt": time.time() * 1000, "cwd": cwd, "args": args,
               "tmux": "s:@1." + os.environ["TMUX_PANE"], "name": "agent", "status": "idle",
               "statusUpdatedAt": (time.time() - 60) * 1000}, f)
print("ARGS", args, flush=True)
for line in sys.stdin:
    print("GOT<" + line.rstrip("\\n") + ">", flush=True)
"""

FAKE_SSH = """#!/bin/sh
# ssh [options] HOST [COMMAND]: run COMMAND in the fake remote home. As with the
# real ssh, a command connects directly if there is no shared connection. The
# file "direct" records that, because a background poll must never do it.
root=$(cd "$(dirname "$0")/.." && pwd)
[ -e "$root/remote-down" ] && { cat "$root/remote-down" >&2; exit 255; }
[ -d "$root/remote" ] || { echo "no remote in this test" >&2; exit 255; }
while [ $# -gt 0 ]; do
  case $1 in
    -O)
      [ "$2" = exit ] && { rm -f "$root/master" "$root/stuck"; exit; }
      [ -e "$root/master" ]; exit ;;
    -fN) touch "$root/master"; exit 0 ;;
    -o)
      case $2 in ControlMaster=auto) touch "$root/master" ;; ProxyCommand=false) shared=1 ;; esac
      shift 2 ;;
    -*) shift ;;
    *) break ;;
  esac
done
shift
# The shared connection is dead, but the ssh process on this machine does not know it.
[ -e "$root/stuck" ] && [ -e "$root/master" ] && [ -z "$FROM_TEST" ] && exec sleep 30
if [ ! -e "$root/master" ] && [ -z "$FROM_TEST" ]; then
  [ -n "$shared" ] && exit 255
  touch "$root/direct"
fi
unset TMUX TMUX_PANE XDG_CACHE_HOME
HOME=$root/remote TMUX_TMPDIR=$root/remote PATH=$root/remote/bin:$PATH exec sh -c "$*"
"""

# tmux uses the default server of the user when TMUX_TMPDIR does not exist. So
# every tmux call of the tests, also from the script and the fake remote, goes
# through this guard, which refuses a server outside of the test folder.
GUARD = """#!/bin/sh
root=ROOT
refuse() { echo "test guard: tmux outside of the test folder: $1" >&2; exit 97; }
case "$TMUX_TMPDIR" in "$root" | "$root"/*) ;; *) refuse "TMUX_TMPDIR=$TMUX_TMPDIR" ;; esac
[ -d "$TMUX_TMPDIR" ] || refuse "no folder $TMUX_TMPDIR"
case "$TMUX" in "" | "$root"/*) ;; *) refuse "TMUX=$TMUX" ;; esac
for a; do case $a in -S*) refuse "-S" ;; esac; done
exec REAL "$@"
"""

REMOTE_CONF = """unbind C-b
set -g prefix C-s
bind -n C-h select-pane -L
bind -n C-l select-pane -R
set -g status-left "<#S> "
"""


def load_module():
    """The script as a module, with its state in a temporary folder."""
    sys.dont_write_bytecode = True
    os.environ["XDG_CACHE_HOME"] = tempfile.mkdtemp(prefix="agents-unit")
    os.environ["AGENTS_WIREGUARD"] = "/nonexistent:/nonexistent"
    atexit.register(shutil.rmtree, os.environ["XDG_CACHE_HOME"], ignore_errors=True)
    loader = importlib.machinery.SourceFileLoader("agents_script", str(SCRIPT))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("agents_script", loader))
    loader.exec_module(module)
    return module


def wait(condition, seconds=12):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if condition():
                return True
        except (StopIteration, LookupError, FileNotFoundError, ValueError):
            pass  # not there yet, or half-written
        time.sleep(0.1)
    return False


class World:
    def __init__(self, remote=False, width=150, height=46):
        self.remove_old()
        self.home = Path(os.path.realpath(tempfile.mkdtemp(prefix="agents-test-")))
        self.width, self.height, self.client = width, height, None
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("TMUX", "CLAUDE", "XDG_", "OP_", "GIT_", "AGENTS_"))}
        self.env["AGENTS_WIREGUARD"] = f"{self.home}/wireguard:{self.home}/wireguard/up"  # never the VPNs of the user
        self.env.update(HOME=str(self.home), TERM="xterm-256color", SHELL="/bin/zsh", TMUX_TMPDIR=str(self.home),
                        PATH=f"{self.home}/bin:{self.env['PATH']}")
        for home in [self.home, *([self.home / "remote"] if remote else [])]:
            for folder in ("bin", ".claude/sessions", ".config/agents", ".cache/agents", "code/plain", "code/repo"):
                (home / folder).mkdir(parents=True)
            self.program(home / "bin/claude", FAKE_CLAUDE)
            self.program(home / "bin/tmux", GUARD.replace("ROOT", f"'{self.home}'").replace("REAL", TMUX))
            (home / ".zshrc").write_text(f"export PATH={home}/bin:$PATH\n")
            for args in (["init", "-q", "-b", "main"],
                         ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "x"]):
                subprocess.run(["git", "-C", str(home / "code/repo"), *args], env=self.env, check=True)
        self.program(self.home / "bin/agents", Path(SCRIPT).read_text())
        self.program(self.home / "bin/ssh", FAKE_SSH)
        self.program(self.home / "bin/pbcopy", "#!/bin/sh\ncat > \"$HOME/clipboard\"\n")
        colors = "".join(f"palette = {i}=#{i:x}0{i:x}0{i:x}0\n" for i in range(16))
        self.program(self.home / "bin/ghostty", f"#!/bin/sh\necho 'background = #000000\nforeground = #ffffff\n{colors}'\n")
        shutil.copy(CONF, self.home / ".tmux.conf")
        (self.home / ".config/agents/hosts").write_text(f"{REMOTE}\n" if remote else "")
        if remote:
            (self.home / "remote/.tmux.conf").write_text(REMOTE_CONF)

    @staticmethod
    def program(path, text):
        path.write_text(text)
        path.chmod(0o755)

    def close(self):
        for server in ("out", "in"):
            self.tmux("kill-server", server=server)
        if (self.home / "remote").is_dir():
            (self.home / "remote-down").unlink(missing_ok=True)
            subprocess.run([str(self.home / "remote/bin/tmux"), "kill-server"], capture_output=True, cwd=self.home,
                           env={**self.env, "TMUX_TMPDIR": str(self.home / "remote")})
        # Keep the bin folders: a process that still runs must find the guard and
        # not the real tmux. They are small, and the next test run removes them.
        for home in (self.home, self.home / "remote"):
            for path in home.iterdir() if home.is_dir() else ():
                if path.name not in ("bin", "remote"):
                    shutil.rmtree(path, ignore_errors=True) if path.is_dir() else path.unlink(missing_ok=True)

    @staticmethod
    def remove_old():
        for home in Path(tempfile.gettempdir()).glob("agents-test-*"):
            with contextlib.suppress(FileNotFoundError):  # another test removed it
                if time.time() - home.stat().st_mtime > 3600:
                    shutil.rmtree(home, ignore_errors=True)

    # ---- tmux
    def tmux(self, *args, server="in"):
        return subprocess.run(["tmux", "-L", server, *args], capture_output=True, text=True,
                              env=self.env, cwd=self.home).stdout.rstrip("\n")

    def remote(self, command):
        return subprocess.run([str(self.home / "bin/ssh"), REMOTE, command], capture_output=True, text=True,
                              env={**self.env, "FROM_TEST": "1"}, cwd=self.home).stdout.strip()

    def session(self, name, command="cat", folder="code/plain"):
        return self.tmux("new-session", "-dP", "-F", "#{pane_id}", "-x", str(self.width), "-y", str(self.height - 1),
                         "-s", name, "-c", str(self.home / folder).replace("#", "##"), command)

    def attach(self, session):
        self.tmux("-f", "/dev/null", "new-session", "-d", "-x", str(self.width), "-y", str(self.height), "-s", "screen",
                  f"TMUX= tmux -L in attach -t '={session}'", server="out")
        self.tmux("set", "-g", "status", "off", server="out")
        self.tmux("pipe-pane", "-t", "screen", f"cat >> {self.home}/raw", server="out")

    def screen(self):
        return self.tmux("capture-pane", "-p", "-t", "screen", server="out")

    def sees(self, text):
        return text in self.screen()

    def press(self, *keys):
        self.tmux("send-keys", "-t", "screen", *keys, server="out")

    def type(self, text):
        self.tmux("send-keys", "-t", "screen", "-l", text, server="out")

    def click(self, column, row, button=0, times=1):
        """times: all in one command, so that a slow computer still makes a double-click."""
        self.type((f"\x1b[<{button};{column};{row}M" + (f"\x1b[<{button};{column};{row}m" if button < 64 else "")) * times)

    def current(self):
        """The session that the client shows."""
        return self.tmux("list-clients", "-F", "#{session_name}")

    def focus(self):
        """The role of the focused pane: "sidebar" or ""."""
        return self.tmux("display-message", "-p", "-t", f"={self.current()}:", "#{@agents_role}")

    def sidebar(self):
        return [line[:35].rstrip() for line in self.screen().split("\n")]

    def row(self, name):
        """The sidebar row of a session, or ""."""
        return next((line for line in self.sidebar()[2:-9] if line[3:].startswith(name + " ")), "")

    def cursor(self):
        """The row of the sidebar with the cursor, or "". It is in reverse video."""
        colors = self.tmux("capture-pane", "-ep", "-t", "screen", server="out").split("\n")
        return next((row for row, line in list(zip(self.sidebar(), colors))[1:] if line.startswith("\x1b[1;7m ")), "")

    def tab(self):
        return json.loads((self.home / ".cache/agents/sidebar.json").read_text())["tab"]

    def raw(self):
        """All that tmux wrote to the terminal."""
        return (self.home / "raw").read_bytes()

    def run(self, *args):
        """Run the script outside of a pane, as a tmux hook does."""
        tmux = self.tmux("display-message", "-p", "#{socket_path},#{pid},0")
        client = self.tmux("list-clients", "-F", "#{client_name}")
        return subprocess.run([str(self.home / "bin/agents"), *args], capture_output=True, text=True,
                              env={**self.env, "TMUX": tmux, "AGENTS_CLIENT": client}, cwd=self.home)

    # ---- agents
    def agents(self, home=None):
        """{session id: content of its state file} of the running fake agents."""
        found = {}
        for path in ((home or self.home) / ".claude/sessions").glob("*.json"):
            try:
                state = json.loads(path.read_text())
                os.kill(state["pid"], 0)
            except (OSError, ValueError):
                continue
            found[state["sessionId"]] = {**state, "path": path}
        return found

    def start_agent(self, session, folder="code/plain", home=None):
        before = set(self.agents(home))
        command = "zsh -lic 'claude; exec zsh -l'"
        if home:
            self.remote(f"tmux new-session -d -x 100 -y 40 -s {session} -c {home / folder} {json.dumps(command)}")
        else:
            self.session(session, command, folder)
        assert wait(lambda: set(self.agents(home)) - before), f"the fake agent {session} did not start"
        return (set(self.agents(home)) - before).pop()

    def set_state(self, agent, status, ago=0, home=None, **extra):
        state = self.agents(home)[agent]
        path = state.pop("path")
        path.write_text(json.dumps({**state, "status": status, "statusUpdatedAt": (time.time() - ago) * 1000, **extra}))

    def says(self, agent, text, home=None):
        """Add a last message to the transcript of an agent."""
        path = next(((home or self.home) / ".claude/projects").glob(f"*/{agent}.jsonl"))
        with open(path, "a") as f:
            f.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}},
                               separators=(",", ":")) + "\n")

    def pane(self, agent):
        return self.agents()[agent]["tmux"].rpartition(".")[2]

    def session_of(self, agent):
        return self.tmux("display-message", "-p", "-t", self.pane(agent), "#{session_name}")

    def text(self, agent):
        return self.tmux("capture-pane", "-p", "-t", self.pane(agent))
