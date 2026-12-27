"""End to end with a remote host, which is a second fake home behind a fake ssh."""
import json
import subprocess
import time
import unittest

from harness import REMOTE, World, wait


class Remote(unittest.TestCase):
    def setUp(self):
        self.w = World(remote=True)
        self.addCleanup(self.w.close)
        self.far = self.w.home / "remote"
        self.w.session("home")
        self.a = self.w.start_agent("alpha", home=self.far)
        self.b = self.w.start_agent("beta", home=self.far)
        self.w.attach("home")
        self.w.run("connect", REMOTE)
        self.see(lambda: self.w.row(f"beta@{REMOTE}"), "no remote rows")

    def see(self, condition, message="", seconds=12):
        if not wait(condition, seconds):
            self.fail(f"{message}\n{self.w.screen()}")

    def go(self, agent):
        self.w.run("go", f"{REMOTE}|" + self.w.agents(self.far)[agent]["tmux"].rpartition(".")[2])

    def test_switching(self):
        w = self.w
        self.go(self.a)
        self.see(lambda: w.current() == f"ssh-{REMOTE}" and w.sees("<alpha>"))
        self.go(self.b)
        self.see(lambda: w.sees("<beta>"))
        w.press("C-s", "Space")
        self.see(lambda: w.sees("<alpha>"), "C-s Space does not go back on the remote")
        w.press("C-s", "s")
        self.see(lambda: w.sees("agents>"), "the picker does not open in a remote session")
        time.sleep(1)
        w.type("home")
        time.sleep(0.6)
        w.press("Enter")
        self.see(lambda: w.current() == "home" and not w.sees("agents>"))
        time.sleep(0.4)  # a popup that closes still takes the keys
        w.press("C-s", "Space")
        self.see(lambda: w.sees("<alpha>"))
        w.press("C-s", "c")  # all other prefix keys belong to the remote tmux
        self.see(lambda: "2" in w.remote("tmux list-windows -t alpha -F '#{session_windows}'"))

    def test_left_and_right(self):
        w = self.w
        self.go(self.a)
        self.see(lambda: w.sees("<alpha>"))
        w.press("C-h")
        self.see(lambda: w.focus() == "sidebar", "C-h does not reach the sidebar")
        w.press("C-l")
        self.see(lambda: w.focus() == "", "C-l does not go back")
        w.remote("tmux split-window -h -t alpha cat")
        at_left = lambda: w.remote("tmux display-message -p -t alpha '#{pane_at_left}'") == "1"
        self.see(lambda: not at_left())
        w.press("C-h")
        self.see(at_left, "C-h must first move between the remote panes")
        self.assertEqual(w.focus(), "")
        time.sleep(0.4)
        w.press("C-h")
        self.see(lambda: w.focus() == "sidebar")
        w.press("C-l")
        self.see(lambda: w.focus() == "")
        w.press("C-l")
        self.see(lambda: not at_left())

    def test_prefix_keys_do_not_act_in_the_sidebar(self):
        w = self.w
        self.go(self.a)
        self.see(lambda: w.sees("<alpha>"))
        w.press("C-h")
        self.see(lambda: w.focus() == "sidebar")
        for key in "dxq":
            w.press("C-s", key)
            time.sleep(0.5)
        self.assertFalse(w.sees("Close "))
        self.assertEqual(w.focus(), "sidebar")

    def test_new_agent_on_the_remote(self):
        w = self.w
        w.press("C-n")
        self.see(lambda: w.sees(f"folder on {REMOTE}>"), "the first remote is the default")
        time.sleep(0.4)
        w.press("BTab")
        self.see(lambda: w.sees("folder on local>"))
        w.press("Tab")
        self.see(lambda: w.sees(f"folder on {REMOTE}>"))
        time.sleep(0.4)
        w.type("repo")
        time.sleep(0.6)
        w.press("Enter")
        self.see(lambda: w.sees("[yes]"))
        w.press("Enter")
        self.see(lambda: any(a["args"] == ["--worktree", "repo"] for a in w.agents(self.far).values()))
        self.see(lambda: w.current() == f"ssh-{REMOTE}" and w.sees("<repo>"))

    def test_break_a_pane_on_the_remote(self):
        w = self.w
        w.remote("tmux split-window -t =beta: 'claude'")
        self.see(lambda: len(w.agents(self.far)) == 3)
        new = next(a for a in w.agents(self.far) if a not in (self.a, self.b))
        pane = w.agents(self.far)[new]["tmux"].rpartition(".")[2]
        w.remote(f"tmux select-pane -t '{pane}' -T 'Second task'")
        w.run("refresh")
        first = w.agents(self.far)[self.b]["tmux"].rpartition(".")[2]
        w.run("go", f"{REMOTE}|{first}")
        self.see(lambda: w.current() == f"ssh-{REMOTE}")
        time.sleep(1)
        w.remote(f"tmux select-pane -t '{pane}'")  # the user moves there, and no poll saw it
        w.press("C-s", "b")
        self.see(lambda: w.remote(f"tmux display-message -p -t '{pane}' '#{{session_name}}'") == "second-task")
        self.see(lambda: w.remote("tmux list-clients -F '#{session_name}'") == "second-task")
        self.assertEqual(w.remote("tmux list-panes -s -t =second-task -F '#{pane_id}'"), pane)
        self.assertEqual(w.current(), f"ssh-{REMOTE}")

    def test_a_poll_never_connects(self):
        w = self.w
        self.assertFalse((w.home / "direct").exists())
        (w.home / "master").unlink()  # the shared connection ends
        for command in (["refresh"], ["list"], ["preview", f"{REMOTE}|%0"], ["left", "", "%0"]):
            w.run(*command)
        time.sleep(4)
        self.assertFalse((w.home / "direct").exists(), "a poll opened a connection of its own")
        # also when it ends between the check and the request
        source = (w.home / "bin/agents").read_text()
        w.program(w.home / "bin/agents2", source.replace("def connected(host):\n", "def connected(host):\n    return True\n", 1))
        w.run("list")
        subprocess.run([str(w.home / "bin/agents2"), "refresh"], env=w.env, cwd=w.home)
        self.assertFalse((w.home / "direct").exists(), "ssh went on without the shared connection")

    def test_new_agent_connects_only_after_enter(self):
        w = self.w
        with open(w.home / ".config/agents/hosts", "a") as f:
            f.write("slow\n")
        ssh = w.home / "bin/ssh"
        ssh.rename(w.home / "bin/ssh-box")
        w.program(ssh, f"""#!/bin/sh
case " $* " in
  *" -O check slow "*) exit 255 ;;
  *"ls -d"*) echo x >> {w.home}/listed ;;
  *" slow "*) echo x >> {w.home}/tried; sleep 2; exit 255 ;;
esac
exec {w.home}/bin/ssh-box "$@"
""")
        w.press("C-n")
        self.see(lambda: w.sees(f"folder on {REMOTE}>") and w.sees("⊘ slow"))
        w.press("Tab")
        self.see(lambda: w.sees("folder on local>"), "the connected machines are not first")
        w.press("Tab")
        self.see(lambda: w.sees("slow is not connected. enter: connect"))
        w.press("Tab")
        self.see(lambda: w.sees(f"folder on {REMOTE}>"))
        self.assertFalse((w.home / "tried").exists(), "tab connects to a machine")
        self.assertEqual((w.home / "listed").read_text(), "x\n", "each tab asks the machine again")
        w.press("BTab")
        self.see(lambda: w.sees("folder on slow>"))
        w.press("Enter")
        self.see(lambda: w.sees("slow is not connected: no reason given"))
        self.assertTrue((w.home / "tried").exists())
        w.press("Escape")
        self.see(lambda: not w.sees("folder on"))
        time.sleep(0.4)  # a popup that closes still takes the keys
        (w.home / "master").unlink()
        w.press("C-n")
        self.see(lambda: w.sees("folder on local>"), "a machine that is not connected is the default")
        w.press("Tab")
        self.see(lambda: w.sees(f"{REMOTE} is not connected"))
        w.press("Enter")
        self.see(lambda: w.sees("~/code/repo") and not w.sees("not connected"), "enter does not connect")

    def test_vpn(self):
        w = self.w
        up = w.home / "wireguard/up"
        up.mkdir(parents=True)
        (w.home / "wireguard/WG.conf").write_text("[Interface]\nDNS = 192.0.2.1\n")
        (w.home / ".config/agents/vpns").write_text("WG = work\n")
        w.program(w.home / "bin/sudo", "#!/bin/sh\nexit 0\n")
        w.program(w.home / "bin/ping", f"#!/bin/sh\n[ ! -e {w.home}/dead ]\n")
        w.program(w.home / "bin/wg-quick", f"""#!/bin/sh
echo "$@" >> {w.home}/wg
case $1 in
  up) echo "[#] route add"; [ -e {w.home}/broken ] && {{ echo "no such interface" >&2; exit 3; }}; echo utun9 > {up}/$2.name; rm -f {w.home}/dead {w.home}/remote-down ;;
  down) rm {up}/$2.name ;;
esac
""")
        calls = lambda: (w.home / "wg").read_text().split("\n")[:-1]
        click = lambda: w.click(8, 1 + next(i for i, line in enumerate(w.sidebar()) if "vpn work" in line))
        (w.home / "master").unlink(missing_ok=True)
        (w.home / "remote-down").touch()
        w.run("vpn-check")  # the sidebar also does it, each 15 seconds
        self.see(lambda: w.sees("vpn work: off"), "no row for the VPN")
        click()
        self.see(lambda: calls() == ["up WG"], "a click does not start the VPN")
        self.see(lambda: (w.home / "master").exists(), "the remote is not connected after the VPN", 25)
        self.see(lambda: any("vpn work" in line and "off" not in line for line in w.sidebar()), "the row does not change")
        (w.home / "dead").touch()
        w.run("vpn-check")
        self.see(lambda: w.sees("vpn work: no answer"), "the sidebar does not see a dead VPN")
        click()
        self.see(lambda: calls()[1:] == ["down WG", "up WG"], "a dead VPN is not started again")
        self.see(lambda: any("vpn work" in line and "answer" not in line for line in w.sidebar()))
        self.see(lambda: not w.sees("VPN work"), "the popup stays open")
        w.press("C-s", "e")
        self.see(lambda: w.focus() == "sidebar")
        w.press("v")
        self.see(lambda: w.sees("disconnect"), "v does not open the menu")
        time.sleep(0.5)
        w.press("d", "Escape")
        self.see(lambda: not w.sees("disconnect"), "escape does not close the menu")
        self.assertEqual(calls()[1:], ["down WG", "up WG"], "escape changes the VPN")
        time.sleep(0.8)
        w.press("v")
        self.see(lambda: w.sees("disconnect"))
        time.sleep(0.5)
        w.press("x", "Up", "BSpace", "d", "Enter")
        self.see(lambda: calls()[-1] == "down WG" and w.sees("vpn work: off"), "it does not stop")
        self.see(lambda: not w.sees("stop the VPN"))
        (w.home / "broken").touch()
        time.sleep(0.8)
        w.press("v")
        self.see(lambda: w.sees("wg-quick failed (exit 3): no such interface"), "the popup does not show the reason")
        (w.home / "broken").unlink()
        time.sleep(0.5)
        w.press("r")
        self.see(lambda: any("vpn work" in line and "off" not in line for line in w.sidebar()), "r does not try again")
        self.see(lambda: not w.sees("start the VPN"))
        w.program(w.home / "bin/wg-quick", f"""#!/bin/sh
echo "$@" >> {w.home}/wg
[ $1 = up ] && {{ echo utun9 > {up}/$2.name; echo "ssh: connect: timed out" > {w.home}/remote-down; rm -f {w.home}/master; }} || rm {up}/$2.name
""")
        time.sleep(0.8)
        w.press("v")
        self.see(lambda: w.sees("disconnect"))
        time.sleep(0.5)
        w.press("r", "Enter")
        self.see(lambda: w.sees("connect: timed out") and w.sees("r = try again"), "no reason for the machine")
        before = calls()
        (w.home / "remote-down").unlink()
        time.sleep(0.5)
        w.press("r")
        self.see(lambda: (w.home / "master").exists(), "r does not connect")
        self.assertEqual(calls(), before, "r starts a VPN again that works")
        self.see(lambda: not w.sees("ssh to"))
        (w.home / "remote-down").write_text("ssh: connect: timed out\n")
        (w.home / "master").unlink()
        time.sleep(0.8)
        w.press("v")
        self.see(lambda: w.sees("disconnect"))
        time.sleep(0.5)
        w.press("r", "Enter")
        self.see(lambda: w.sees("connect: timed out") and w.sees("r = try again"))
        before = calls()
        (w.home / "dead").touch()  # now the VPN stops working too
        time.sleep(0.5)
        w.press("r")
        self.see(lambda: calls()[len(before):] == ["down WG", "up WG"], "r does not start the dead VPN")

    def test_build_server(self):
        w = self.w
        far = w.home / "remote"
        (w.home / ".config/agents/build-server.sh").write_text(f"""# host: {REMOTE}
if [ "$1" = logs ]; then
  echo "$2" >> ~/logs; echo "log of $2"; [ "$2" = run-2 ] || exec sleep 300; exit 0
fi
cat ~/builds
""")
        now = lambda ago: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - ago))
        (far / "builds").write_text(f"on\nfirst\trunning\trun-1\t{now(720)}\t\nsecond\tsucceeded\trun-2\t{now(7300)}\tsam\n")
        click = lambda what: w.click(8, 1 + next(i for i, line in enumerate(w.sidebar()) if what in line))
        w.run("build-check")  # the sidebar also does it
        self.see(lambda: w.sees("build server: 1 running") and w.sees("first") and w.sees("12m"), "no builds in the sidebar", 40)
        click("first")
        self.see(lambda: w.sees("log of run-1"), "a click does not show the log")
        time.sleep(0.8)
        w.press("Escape")
        self.see(lambda: not w.sees("log of run-1"), "escape does not close the log")
        click("second")
        self.see(lambda: w.sees("log of run-2") and w.sees("esc = close"), "no log of the build that ended")
        time.sleep(0.8)
        w.press("Escape")
        self.see(lambda: not w.sees("log of run-2"))
        self.assertEqual((far / "logs").read_text().split(), ["run-1", "run-2"])
        (far / "builds").write_text("off\n")
        w.run("build-check")
        self.see(lambda: w.sees("build server: off"), "the row does not change")
        click("first")
        self.see(lambda: w.sees("The build server is off"), "no message that it is off")
        time.sleep(0.8)
        w.press("Escape")
        self.see(lambda: not w.sees("The build server is off"))
        self.assertEqual((far / "logs").read_text().split(), ["run-1", "run-2"], "it asks for a log of a server that is off")

    def test_build_server_graphs(self):
        w = self.w
        far = w.home / "remote"
        (w.home / ".config/agents/build-server.sh").write_text(f"""# host: {REMOTE}
[ "$1" = list ] && {{ cat ~/builds; exit; }}
[ -e ~/slow ] && sleep 30
[ "$1" = logs ] && {{ echo "log of $2"; exit; }}
[ "$1" = stats ] && cat ~/stats
""")
        now = time.time() // 60 * 60
        stamp = lambda at: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))
        (far / "builds").write_text(f"on\ntask\trunning\trun-1\t{stamp(now - 1200)}\tsam\tsome-api\tABC-12\tDo the thing\t\t\n"
                                    f"other\tsucceeded\trun-2\t{stamp(now - 7200)}\t\tsome-fe\tABC-34\tAn older thing\t{stamp(now - 3600)}\t2.5\n")
        (far / "stats").write_text("8\t34359738368\n" + "".join(
            f"{stamp(now - ago * 60)}\t{cpu}\t{ram * 2 ** 30}\n" for start, cpu, ram in ((600, 0.4, 9), (30, 0.6, 30))
            for ago in range(start, start - 30, -1)))
        w.run("build-check")
        self.see(lambda: w.sees("1 running"), "no build server in the sidebar", 40)
        w.click(8, 1 + next(i for i, line in enumerate(w.sidebar()) if "build server" in line))
        self.see(lambda: w.sees("ABC-12") and w.sees("Do the thing") and w.sees("ABC-34") and w.sees("$2.50"), "no table of the builds")
        w.press("Down", "Enter")
        self.see(lambda: w.sees("log of run-2"), "enter does not show the log")
        w.press("Escape")
        self.see(lambda: w.sees("ABC-12") and not w.sees("log of"), "the table does not come back after the log")
        w.press("Tab")
        self.see(lambda: w.sees("average 60%") and w.sees("average 30 GB") and w.sees("- now"), "no graphs")
        self.see(lambda: w.sees("ABC-12 task, sam"), "no build below the graphs")
        w.press("Down")
        self.see(lambda: w.sees("average 40%") and w.sees("average 9 GB"), "down does not show the time before")
        w.press("Up")
        self.see(lambda: w.sees("average 60%"))
        w.press("Escape")
        self.see(lambda: not w.sees("BUILD SERVER"), "escape does not close the graphs")
        (far / "slow").touch()
        time.sleep(0.8)
        w.press("C-s", "e")
        self.see(lambda: w.focus() == "sidebar")
        w.press("b")
        self.see(lambda: w.sees("ABC-12"))
        w.press("Down", "Enter")
        self.see(lambda: w.sees("An older thing") and w.sees("esc = close the log"))
        w.press("Escape")
        self.see(lambda: w.sees("ABC-12") and not w.sees("close the log"), "escape waits for a slow log", 3)
        w.press(*["Down"] * 40)
        time.sleep(0.5)
        self.assertTrue(w.sees("ABC-12"), "many arrow keys close the popup")
        w.press("Tab")
        self.see(lambda: w.sees("average 60%") and w.sees("refreshing"), "a slow server hides the known data")
        w.press("Escape")
        self.see(lambda: not w.sees("BUILD SERVER"), "escape waits for the server", 4)
        # The end of a build is the first check without it.
        (far / "slow").unlink()
        (far / "builds").write_text(f"on\ntask\tsucceeded\trun-1\t{stamp(now - 1200)}\t\n")
        w.run("build-check")
        known = json.loads((w.home / ".cache/agents/builds.json").read_text())["runs"][0]
        self.assertLess(time.time() - known["end"], 60)

    def test_escape_closes_the_popups(self):
        w = self.w
        (w.home / ".config/agents/actions").write_text("hello = echo hi\n")
        client = w.tmux("list-clients", "-F", "#{client_name}")
        for args, shown in (("keys", "IN ANY PANE"), ("pick", "enter:"), ("new", "folder on"), ("restore", "No lost"),
                            (f"do {REMOTE} hello", "hello done"), (f"do {REMOTE} nothing", "unknown host or helper")):
            popup = subprocess.Popen(["tmux", "-L", "in", "display-popup", "-c", client, "-e", f"AGENTS_CLIENT={client}",
                                      "-w", "80%", "-h", "80%", "-E", f"{w.home}/bin/agents {args}"], env=w.env, cwd=w.home)
            self.see(lambda: w.sees(shown), f"no popup: {args}")
            time.sleep(0.5)
            w.press("Escape")
            self.see(lambda: not w.sees(shown), f"escape does not close: {args}")
            popup.wait(10)

    def test_a_dead_link_does_not_stop_the_connection(self):
        w = self.w
        (w.home / "master").unlink(missing_ok=True)
        link = w.home / f".cache/agents/cm-{REMOTE}"
        link.symlink_to("gone")
        self.assertIn("connected", w.run("connect", REMOTE).stdout)
        self.assertFalse(link.is_symlink())

    def test_a_stuck_connection_is_replaced(self):
        w = self.w
        cache = w.home / f".cache/agents/host-{REMOTE}.json"
        (w.home / "stuck").touch()
        time.sleep(1)
        before = json.loads(cache.read_text())["at"]
        self.assertIn("connected", w.run("connect", REMOTE).stdout)
        self.assertFalse((w.home / "stuck").exists(), "the stuck connection is still in use")
        self.see(lambda: json.loads(cache.read_text())["at"] > before, "no new data", 25)

    def test_a_click_shows_the_connection(self):
        w = self.w
        (w.home / "remote-down").write_text("ssh: connect to host box port 22: Can't assign requested address\n")
        (w.home / "master").unlink()
        cache = w.home / f".cache/agents/host-{REMOTE}.json"
        time.sleep(3)
        data = json.loads(cache.read_text())
        cache.write_text(json.dumps({**data, "at": data["at"] - 600}))
        self.see(lambda: w.sees(f"⊘ {REMOTE}: click to connect"))
        w.click(8, 1 + next(i for i, line in enumerate(w.sidebar()) if "⊘" in line))
        self.see(lambda: w.sees(f"CONNECT TO {REMOTE}") and w.sees("assign requested address") and w.sees("no free network ports"),
                 "the popup does not show the reason")
        (w.home / "remote-down").unlink()
        time.sleep(0.5)
        w.press("r")
        self.see(lambda: w.sees("2 agents"), "r does not try again")
        self.see(lambda: not w.sees("CONNECT TO"), "the popup stays open")
        self.see(lambda: not any("⊘" in line for line in w.sidebar()))

    def test_logins(self):
        w = self.w
        w.program(w.home / "bin/gcloud", f"""#!/bin/sh
case "$*" in
  *print-access-token) [ -e "{w.home}/in-$2" ] && {{ echo SECRET; exit; }}; cat {w.home}/why >&2; exit 1 ;;
  *login) echo "$*" >> {w.home}/logins; [ -e {w.home}/refuse ] && exit 1; touch "{w.home}/in-$2" ;;
esac
""")
        (w.home / ".config/gcloud").mkdir()
        (w.home / "why").write_text("Reauthentication failed. Please run: gcloud auth login\n")
        w.run("login-check")
        self.see(lambda: w.sees("gcloud: logged out") and w.sees("gcloud apps: logged out"), "no rows for the logins")
        (w.home / "refuse").touch()
        w.click(8, 1 + next(i for i, line in enumerate(w.sidebar()) if "gcloud apps" in line))
        self.see(lambda: w.sees("the login failed (exit 1)"))
        (w.home / "refuse").unlink()
        time.sleep(0.5)
        w.press("Escape")
        self.see(lambda: not w.sees("the login failed"))
        time.sleep(0.8)
        w.click(8, 1 + next(i for i, line in enumerate(w.sidebar()) if "gcloud apps" in line))
        self.see(lambda: w.sees("gcloud apps is logged in"))
        self.assertEqual((w.home / "logins").read_text().split("\n")[:-1], ["auth application-default login"] * 2)
        self.see(lambda: any("gcloud apps" in line and "out" not in line for line in w.sidebar()), "the row does not change")
        self.see(lambda: w.sees("gcloud: logged out"), "the other login changes too")
        for file in (w.home / ".cache/agents").iterdir():
            self.assertFalse(file.is_file() and b"SECRET" in file.read_bytes(), f"a token is in {file}")

    def test_states_and_offline(self):
        w = self.w
        w.says(self.a, "Shall I?", home=self.far)
        w.set_state(self.a, "idle", home=self.far)
        self.see(lambda: w.row(f"alpha@{REMOTE}")[1:2] == "?", "no question from the remote")
        (w.home / "remote-down").touch()
        cache = w.home / f".cache/agents/host-{REMOTE}.json"
        time.sleep(4)
        data = json.loads(cache.read_text())
        cache.write_text(json.dumps({**data, "at": data["at"] - 600}))  # as if ten minutes went by
        self.see(lambda: w.sees(f"⊘ {REMOTE}: click to connect"), "the first tab does not say it")
        (w.home / "remote-down").unlink()
        self.see(lambda: not any("⊘" in line for line in w.sidebar()), seconds=25)


if __name__ == "__main__":
    unittest.main()
