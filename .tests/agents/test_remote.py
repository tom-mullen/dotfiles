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
        self.see(lambda: w.current() == "home")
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
        self.see(lambda: w.sees("slow does not answer. enter: connect"))
        self.assertTrue((w.home / "tried").exists())
        w.press("Escape")
        self.see(lambda: not w.sees("folder on"))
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
  up) echo utun9 > {up}/$2.name; rm -f {w.home}/dead {w.home}/remote-down ;;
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
        self.see(lambda: not w.sees("Connecting"))
        time.sleep(2)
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
        self.assertTrue(w.sees(f"Nothing else ({REMOTE} offline)"))
        (w.home / "remote-down").unlink()
        self.see(lambda: not any("⊘" in line for line in w.sidebar()), seconds=25)


if __name__ == "__main__":
    unittest.main()
