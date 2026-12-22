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
        self.see(lambda: any(f"{REMOTE} OFFLINE" in line for line in w.sidebar()[:4]), "the first tab does not say it")
        self.assertTrue(w.sees(f"Nothing else ({REMOTE} offline)"))
        (w.home / "remote-down").unlink()
        self.see(lambda: not any("OFFLINE" in line for line in w.sidebar()), seconds=25)


if __name__ == "__main__":
    unittest.main()
