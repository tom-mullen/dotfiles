"""End to end on one machine: the sidebar, the popups and the keys."""
import json
import os
import re
import subprocess
import time
import unittest

from harness import DAY, World, wait


class Local(unittest.TestCase):
    """Each test has its own servers, so tests can run in any order."""

    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)

    def see(self, condition, message="", seconds=12):
        if not wait(condition, seconds):
            self.fail(f"{message}\n{self.w.screen()}")

    def cursor_to(self, name):
        self.see(lambda: self.w.focus() == "sidebar", "the sidebar has no focus")
        for _ in range(12):
            if f" {name} " in self.w.cursor():
                return
            self.w.press("j")
            time.sleep(0.2)
        self.fail(f"no row {name}\n{self.w.screen()}")

    def test_restore_after_a_restart(self):
        w = self.w
        w.session("home")
        old = [w.start_agent("one"), w.start_agent("two", "code/repo")]
        w.tmux("split-window", "-d", "-t", "=two:", "-c", str(w.home / "code/plain"), "zsh -lic 'claude; exec zsh -l'")
        w.attach("home")
        self.see(lambda: len(w.agents()) == 3 and (w.home / ".cache/agents/known.json").exists())
        w.set_state(old[0], "idle", ago=30 * DAY)  # an old agent comes back too
        time.sleep(4)  # one more poll, so that all three are recorded
        before = w.agents()
        w.tmux("kill-server")
        self.see(lambda: not w.agents())
        w.tmux("kill-server", server="out")
        w.session("home")
        w.start_agent("one")  # the name is in use again
        w.attach("home")
        self.see(lambda: w.sees("3 lost agents"), "the sidebar does not offer them")
        w.press("C-s", "R")
        self.see(lambda: w.sees("reopen>"))
        time.sleep(0.6)
        w.press("Enter")
        self.see(lambda: set(before) <= set(w.agents()), "not all agents are back")
        for agent, state in before.items():
            self.assertEqual(w.agents()[agent]["args"], ["--resume", agent])
            self.assertEqual(w.agents()[agent]["cwd"], state["cwd"])
        self.assertEqual(sorted(w.session_of(a) for a in before), ["one-2", "two", "two"])
        self.see(lambda: not w.sees("lost agent"), "the offer stays")

    def test_restore_all_without_a_list(self):
        w = self.w
        w.session("home")
        agents = {w.start_agent("one"), w.start_agent("two")}
        w.attach("home")
        self.see(lambda: w.row("two"))
        time.sleep(4)
        w.tmux("kill-server")
        self.see(lambda: not w.agents())
        w.session("home")
        self.assertEqual(w.run("restore", "--all").stdout.splitlines()[-1], "Reopened 2 of 2 agents.")
        self.see(lambda: agents == set(w.agents()))

    def test_restore_does_not_start_an_agent_that_runs_in_the_background(self):
        w = self.w
        w.session("home")
        agent = w.start_agent("one")
        w.run("list")
        w.tmux("kill-server")
        self.see(lambda: not w.agents())
        w.session("home")
        state = w.home / f".claude/sessions/{os.getpid()}.json"
        state.write_text(json.dumps({"pid": os.getpid(), "sessionId": agent, "jobId": agent[:8], "status": "busy"}))
        result = w.run("restore", "--all")
        self.assertIn(f"claude attach {agent[:8]}", str(getattr(result, "stdout", result)))
        self.assertNotIn("one", w.tmux("list-sessions", "-F", "#{session_name}").split())
        state.unlink()
        w.run("restore", "--all")
        self.see(lambda: agent in w.agents())

    def test_restore_keeps_an_agent_that_does_not_start(self):
        w = self.w
        w.session("home")
        (w.home / "code/C#Sharp").mkdir()
        agent = w.start_agent("one", "code/C#Sharp")
        w.run("list")
        w.tmux("kill-server")
        self.see(lambda: not w.agents())
        w.session("home")
        good = (w.home / "bin/claude").read_text()
        w.program(w.home / "bin/claude", "#!/bin/sh\necho please log in\nexit 1\n")
        w.run("restore", "--all")
        time.sleep(1.5)
        w.program(w.home / "bin/claude", good)
        self.assertEqual(w.agents(), {})
        w.attach("home")
        w.press("C-s", "R")
        self.see(lambda: w.sees("reopened") and w.sees("reopen>"), "the agent is not in the list any more")
        time.sleep(0.5)
        w.press("Tab", "Enter")
        self.see(lambda: agent in w.agents())
        self.assertTrue(w.agents()[agent]["cwd"].endswith("C#Sharp"))

    def test_restore_many_old_agents_with_one_key(self):
        w = self.w
        w.session("home")
        for i in range(19):
            w.session(f"s{i:02}", "zsh -lic 'claude; exec zsh -l'")
        self.see(lambda: len(w.agents()) == 19, seconds=25)
        for i, agent in enumerate(w.agents()):
            w.set_state(agent, "idle", ago=(i + 1) * 3 * DAY)
        w.run("list")
        before = {w.session_of(agent): agent for agent in w.agents()}
        w.tmux("kill-server")
        self.see(lambda: not w.agents())
        w.session("home")
        w.attach("home")
        self.see(lambda: w.sees("19 lost agents"))
        w.press("C-s", "R")
        self.see(lambda: w.sees("reopen>"))
        time.sleep(0.6)
        w.press("Enter")
        self.see(lambda: len(w.agents()) == 19, "one Enter does not reopen all", 40)
        self.assertEqual({w.session_of(agent): agent for agent in w.agents()}, before)
        self.see(lambda: w.sees("Need 0") and w.sees("15 older than 2w"), "quiet agents look new after a restart")
        w.set_state(before["s09"], "idle", ago=-200)  # it worked again
        self.see(lambda: w.row("s09")[1:2] == "✓")

    def test_reply_and_close(self):
        w = self.w
        w.session("home")
        agent = w.start_agent("work")
        w.attach("home")
        self.see(lambda: w.row("work"))
        w.press("F8")
        self.cursor_to("work")
        w.press("r")
        self.see(lambda: w.sees("reply to"))
        time.sleep(0.4)
        w.type("yes, it's $HOME; `id`")
        time.sleep(0.3)
        w.press("Enter")
        self.see(lambda: "GOT<yes, it's $HOME; `id`>" in w.text(agent), "the text did not arrive unchanged")
        self.see(lambda: not w.sees("reply to"))
        w.set_state(agent, "waiting", waitingFor="permission")
        self.see(lambda: w.row("work")[1:2] == "●")
        w.press("r")
        self.see(lambda: w.sees("has a dialog open"), "a dialog must not be answered from here")
        w.press("Enter")
        self.see(lambda: not w.sees("has a dialog"))
        time.sleep(0.5)
        self.assertEqual(w.text(agent).count("GOT<"), 1)
        w.press("d")
        self.see(lambda: w.sees("Close work"))
        w.press("n")
        time.sleep(1)
        self.assertIn(agent, w.agents())
        w.press("d")
        self.see(lambda: w.sees("Close work"))
        time.sleep(0.6)
        w.press("y")
        self.see(lambda: agent not in w.agents() and "work" not in w.tmux("list-sessions", "-F", "#{session_name}"))
        time.sleep(1)
        self.assertFalse(w.sees("lost agent"), "a closed agent is not a lost one")

    def test_questions_and_notifications(self):
        w = self.w
        w.session("home")
        agent = w.start_agent("work")
        w.attach("home")
        self.see(lambda: w.row("work"))
        w.says(agent, "Tests pass. Shall I merge it?")
        w.set_state(agent, "idle")
        self.see(lambda: w.row("work")[1:2] == "?", "no symbol for a question")
        self.assertNotIn(b"]777;", w.raw(), "no notification while the terminal has the focus")
        w.tmux("switch-client", "-t", "=work")
        time.sleep(4)
        self.assertEqual(w.row("work")[1:2], "?", "a look must not remove the question")
        w.tmux("switch-client", "-t", "=home")
        w.type("\x1b[O")  # the terminal loses the focus
        self.see(lambda: "focused" not in w.tmux("list-clients", "-F", "#{client_flags}"))
        w.set_state(agent, "busy")
        self.see(lambda: w.row("work")[1:2] == "❯")
        w.set_state(agent, "waiting", waitingFor="permission")
        self.see(lambda: w.raw().count(b"\x1b]777;notify;work ") == 1, "no notification")
        colors = w.tmux("capture-pane", "-ep", "-t", "screen", server="out").split("\n")
        self.assertTrue(any(re.search("\x1b\\[31m●.*38;2;102;102;102m.*work", line) for line in colors), "the mark fades, or the name does not")
        time.sleep(4)
        self.assertEqual(w.raw().count(b"]777;"), 1, "one change, one notification")
        w.type("\x1b[I")
        w.set_state(agent, "busy")
        w.says(agent, "Merged.")
        w.set_state(agent, "idle")
        self.see(lambda: w.row("work")[1:2] == "✓", seconds=16)

    def test_fast_keys_do_not_reach_the_agent(self):
        w = self.w
        first, second = w.start_agent("one"), w.start_agent("two")
        w.attach("one")
        self.see(lambda: w.row("two"))
        self.type_with("C-n", "plain")
        self.see(lambda: w.sees("name>") and w.sees("~/code/plain"), "the keys did not wait for the popup")
        w.press("Escape")
        self.see(lambda: w.sees("folder on"))
        time.sleep(0.4)
        w.press("Escape")
        self.see(lambda: not w.sees("folder on"))
        w.set_state(second, "waiting", waitingFor="permission")
        self.see(lambda: w.row("two")[1:2] == "●")
        self.type_with("F9", "yes")
        self.see(lambda: "GOT<yes>" in w.text(second), "the text did not go to the new agent")
        self.assertNotIn("GOT", w.text(first))

    def type_with(self, key, text):
        """Separate keys without a pause, which is faster than any fingers."""
        for k in (key, *text, "Enter"):
            self.w.press(k)

    def test_a_word_in_the_sidebar_closes_nothing(self):
        w = self.w
        w.session("home")
        agents = [w.start_agent(name) for name in ("one", "two", "three")]
        w.attach("one")
        self.see(lambda: w.row("three"))
        w.press("F8")
        self.see(lambda: w.focus() == "sidebar")
        for text in ("dy", "\x1b[200~dy\x1b[201~", "\x1b[3~", "\x1b[5~", "\x1bq"):
            w.type(text)
            time.sleep(0.7)
        w.press("d")
        time.sleep(0.6)
        self.assertTrue(w.sees("Close one?"))
        w.tmux("select-pane", "-t", w.pane(agents[0]))
        self.see(lambda: not w.sees("Close "), "the question stays without the focus")
        self.assertEqual(set(agents), set(w.agents()))
        self.assertEqual(w.tab(), "Recent", "a part of an unknown key changed the tab")

    def test_the_cursor_stays_when_a_row_leaves_the_tab(self):
        w = self.w
        w.session("home")
        agents = {name: w.start_agent(name) for name in ("a1", "b2", "c3", "d4")}
        for agent in agents.values():
            w.set_state(agent, "waiting", waitingFor="permission")
        w.attach("home")
        self.see(lambda: w.sees("Need 4"))
        w.press("F8")
        self.see(lambda: w.focus() == "sidebar")
        w.press("2")
        self.cursor_to("c3")
        w.press("x")
        self.see(lambda: " d4 " in w.cursor(), "x does not go to the next row")
        w.press("k")
        self.see(lambda: " b2 " in w.cursor())
        w.set_state(agents["b2"], "busy")
        self.see(lambda: " d4 " in w.cursor(), "the cursor jumps")

    def test_hide_and_narrow_window(self):
        w = self.w
        w.session("home")
        w.start_agent("one")
        w.attach("one")
        self.see(lambda: w.row("one"))
        w.press("C-z")
        self.see(lambda: not w.row("one"))
        w.press("F8")
        self.see(lambda: w.focus() == "sidebar" and w.row("one"))
        w.press("Escape")
        self.see(lambda: not w.row("one"), "the zoom does not come back")
        w.press("C-z")
        w.press("F8")
        self.see(lambda: w.focus() == "sidebar")
        w.press("?")
        self.see(lambda: w.sees("IN THE SIDEBAR"))
        w.press("Enter")
        self.see(lambda: not w.sees("IN THE SIDEBAR"))
        time.sleep(0.5)
        w.press("q")
        self.see(lambda: "sidebar" not in w.tmux("list-panes", "-a", "-F", "#{@agents_role}"))
        w.tmux("resize-window", "-t", "=screen:", "-x", "100", server="out")
        time.sleep(1)
        w.press("F8")
        self.see(lambda: w.sees("too narrow"), "no reason why there is no sidebar")
        w.press("C-s", "A")
        self.see(lambda: w.sees("no remotes in"), "an error in a popup is not visible")

    def test_the_width_that_the_user_sets_stays(self):
        w = self.w
        for name in ("one", "two"):
            w.session(name, "cat")
        w.start_agent("a-session-with-a-name-of-forty-letters-x")
        w.attach("one")
        self.see(lambda: "Recent" in w.sidebar()[0])
        widths = lambda: set(w.tmux("list-panes", "-a", "-f", "#{==:#{@agents_role},sidebar}", "-F", "#{pane_width}").split())
        self.see(lambda: widths() == {"36"})
        pane = w.tmux("list-panes", "-t", "=one:", "-f", "#{==:#{@agents_role},sidebar}", "-F", "#{pane_id}")
        w.tmux("resize-pane", "-t", pane, "-x", "56")
        self.see(lambda: w.sees("a-session-with-a-name-of-forty-letters-x"), "the names do not use the new width")
        self.see(lambda: widths() == {"56"}, "the other sidebars do not follow")
        w.tmux("split-window", "-h", "-t", "=one:", "cat")
        w.tmux("kill-pane", "-t", "=one:")
        w.session("three", "cat")
        w.tmux("switch-client", "-t", "=three")
        self.see(lambda: w.current() == "three" and "Recent" in w.sidebar()[0])
        time.sleep(3.5)
        self.assertEqual(widths(), {"56"}, "a change of the layout changes the width")
        w.tmux("resize-window", "-t", "=two:", "-x", "120")
        w.tmux("switch-client", "-t", "=two")
        time.sleep(4)
        self.assertEqual(widths(), {"56"}, "a change of the window changes the width")

    def test_tabs_and_cursor(self):
        w = self.w
        w.session("home")
        agents = [w.start_agent(name) for name in ("busy", "plain")]
        w.set_state(agents[0], "busy")
        w.attach("plain")
        self.see(lambda: w.row("busy")[1:2] == "❯")
        self.assertEqual(w.tab(), "Recent")
        pane = next(line.split()[0] for line in w.tmux("list-panes", "-t", "=plain:", "-F", "#{pane_id} #{@agents_role}").split("\n")
                    if line.endswith("sidebar"))
        normal = lambda: "38;2;" not in w.tmux("capture-pane", "-ep", "-t", pane)
        self.assertFalse(normal(), "the sidebar is not faded")
        w.press("F8")
        self.see(normal, "the sidebar stays faded with the focus", seconds=2)
        w.press("Escape")
        self.see(lambda: not normal(), "the sidebar is not faded again", seconds=2)
        w.press("F8")
        self.cursor_to("plain")
        for _ in range(5):
            w.press("k")
        self.see(lambda: not w.cursor(), "k does not reach the tabs")
        w.press("l")
        self.see(lambda: w.tab() == "Need")
        w.press("Right")
        self.see(lambda: w.tab() == "Busy")
        w.press("h")
        self.see(lambda: w.tab() == "Need")
        w.press("5")
        self.see(lambda: w.tab() == "All")
        w.press("j")
        self.see(lambda: w.cursor(), "j does not go back to the list")
        w.press("Escape")
        self.see(lambda: w.focus() == "", "escape does not give the focus back")
        w.press("C-s", "f")
        self.see(lambda: w.tab() == "Recent")
        w.click(next(i for i, line in enumerate(w.sidebar()[0].split("Busy")) if i == 0) + w.sidebar()[0].index("Busy") + 2, 1)
        self.see(lambda: w.tab() == "Busy", "a click does not change the tab")
        self.assertEqual(w.focus(), "", "a click must not take the focus")
        self.assertTrue(w.row("busy"))
        w.click(8, 1 + next(i for i, line in enumerate(w.sidebar()) if " busy " in line and i > 0))
        self.see(lambda: w.current() == "busy", "a click does not go to the agent")
        w.press("C-s", "Space")
        self.see(lambda: w.current() == "plain", "C-s Space does not go back")

    def test_new_agent(self):
        w = self.w
        w.session("home")
        w.attach("home")
        subprocess.run(["git", "-C", str(w.home / "code/repo"), "worktree", "add", "-q", str(w.home / "code/linked")],
                       env=w.env, check=True, capture_output=True)

        def folder(query):
            self.see(lambda: not w.sees("name>") and not w.sees("folder on"))
            time.sleep(0.4)
            w.press("C-n")
            self.see(lambda: w.sees("folder on local>"))
            time.sleep(0.4)
            w.type(query)
            time.sleep(0.6)
            w.press("Enter")

        folder("repo")
        self.see(lambda: w.sees("[yes]"), "a git project gets a worktree by default")
        w.press("Tab")
        self.see(lambda: w.sees("[no]"))
        w.press("Tab")
        self.see(lambda: w.sees("[yes]"))
        w.press("Enter")
        self.see(lambda: any(a["args"] == ["--worktree", "repo"] for a in w.agents().values()))
        self.see(lambda: w.current() == "repo")
        folder("linked")
        self.see(lambda: w.sees("[no]"), "a worktree is not split again by default")
        w.press("Escape")
        self.see(lambda: w.sees("folder on local>"), "escape goes back to the folders")
        time.sleep(0.4)
        w.press("Escape")
        folder("plain")
        self.see(lambda: w.sees("name>"))
        self.assertFalse(w.sees("[yes]") or w.sees("[no]"), "no worktree question without git")
        w.press("Enter")
        self.see(lambda: any(a["args"] == [] and a["cwd"].endswith("plain") for a in w.agents().values()))
        self.see(lambda: w.current() == "plain", "the client does not go to the new agent")
        folder("nothing-here")
        self.see(lambda: w.sees("No folder ~/code/nothing-here"))

    def test_a_wide_title_does_not_break_the_rows(self):
        w = self.w
        w.session("home")
        agent = w.start_agent("wide")
        w.start_agent("other")
        w.tmux("select-pane", "-t", w.pane(agent), "-T", "\u6f22\u5b57" * 15)
        w.attach("home")
        self.see(lambda: w.row("wide") and w.row("other"))
        w.tmux("split-window", "-d", "-t", "=wide:", "claude")
        self.see(lambda: len(w.agents()) == 3)
        shown = lambda: next(line.partition("│")[0] for line in w.screen().split("\n") if "漢" in line.partition("│")[0])
        self.see(lambda: re.search(r"漢.*\.\. +(now|\d+[mh]) *$", shown()), "a wide title has no age")
        self.assertTrue(w.sees("   wide ") and w.row("other"), w.screen())

    def test_the_cursor_in_the_inbox(self):
        w = self.w
        w.height = 30
        w.session("home")
        names = [f"s{i:02}" for i in range(24)]
        for name in names:
            w.session(name, "claude")
        self.see(lambda: len(w.agents()) == 24, seconds=30)
        agents = {w.session_of(agent): agent for agent in w.agents()}
        for i, name in enumerate(names):
            w.set_state(agents[name], "idle", ago=13 * 3600 + i * 60)
        for i, name in enumerate(("s20", "s21")):
            w.set_state(agents[name], "waiting", ago=(16 + i) * 3600, waitingFor="permission")
        w.attach("home")
        self.see(lambda: w.sees("Inbox 2"))
        w.press("F8")
        self.see(lambda: w.focus() == "sidebar")
        cursor = lambda: w.cursor()[3:6]
        self.see(lambda: cursor() == "s20")
        w.press("x")
        self.see(lambda: w.sees("Inbox 1") and cursor() == "s21", "x does not go to the next agent of the inbox")
        w.press("x")
        self.see(lambda: not w.sees("Inbox") and cursor(), "no cursor after the last agent of the inbox")
        for _ in range(18):
            w.press("j")
        time.sleep(0.5)
        at = cursor()
        self.assertTrue(at)
        w.set_state(agents["s23"], "waiting", waitingFor="permission")
        self.see(lambda: w.sees("Need 1"))
        self.see(lambda: cursor() == at, "a new agent in the inbox moves the cursor out of view")
        w.press("C-k")
        self.see(lambda: cursor() == "s23" and w.sees("Inbox 1"), "C-k does not go to the top of the inbox")
        self.assertEqual(w.focus(), "sidebar")

    def test_break_a_pane_into_a_session(self):
        w = self.w
        w.session("home")
        first = w.start_agent("work")
        w.tmux("split-window", "-t", "=work:", "-c", str(w.home), "claude")
        self.see(lambda: len(w.agents()) == 2)
        second = next(a for a in w.agents() if a != first)
        pid = w.tmux("display-message", "-p", "-t", w.pane(second), "#{pane_pid}")
        w.tmux("select-pane", "-t", w.pane(second), "-T", "Fix the login page: part two of the plan")
        w.attach("work")
        self.see(lambda: w.sees("Fix the login"))
        w.press("C-s", "b")
        self.see(lambda: w.current() == "fix-the-login-page-part")
        self.assertEqual(w.tmux("display-message", "-p", "-t", w.pane(second), "#{session_name} #{pane_pid}"), f"fix-the-login-page-part {pid}")
        self.assertEqual(w.session_of(first), "work")
        self.see(lambda: w.tmux("list-panes", "-s", "-t", "=fix-the-login-page-part", "-F", "#{window_index} #{@agents_role}").split("\n")
                 == ["1 sidebar", "1 "], "the first pane of the new session is still there")
        self.see(lambda: w.row("work") and w.row("fix-the-login-page-part"))
        w.press("C-s", "b")
        self.see(lambda: w.sees("already alone"))
        time.sleep(1)
        w.tmux("split-window", "-t", "=fix-the-login-page-part:", "-c", str(w.home))
        time.sleep(1)
        w.press("C-s", "b")
        self.see(lambda: w.current() == "fix-the-login-page-part-2", "a shell gets the name of its session")
        self.assertEqual(w.focus(), "")

    def test_break_takes_the_pane_of_its_own_client(self):
        w = self.w
        w.session("home", "cat")
        w.tmux("split-window", "-t", "=home:", "cat")
        w.attach("home")
        self.see(lambda: "Recent" in w.sidebar()[0])
        w.press("F8")
        self.see(lambda: w.focus() == "sidebar")
        w.press("C-s", "b")
        self.see(lambda: w.sees("go to the pane first"))
        w.press("Escape")
        self.see(lambda: w.focus() == "")
        # tmux can take the newest session for the one of the client
        w.tmux("new-session", "-d", "-s", "other", "-x", "150", "-y", "40", "cat")
        w.tmux("split-window", "-t", "=other:", "cat")
        w.run("break")
        self.see(lambda: w.current() == "home-2")
        panes = lambda name: [line.split() for line in w.tmux("list-panes", "-s", "-t", f"={name}", "-F", "#{pane_active} #{@agents_role}").split("\n")]
        self.assertEqual(sum(len(pane) == 1 for pane in panes("other")), 2, "a pane of another session moved")
        self.assertIn(["1"], panes("home"), "the focus of the old window is in the sidebar")
        w.press("C-s", "Space")
        self.see(lambda: w.current() == "home", "back does not go to the old session")

    def test_the_other_panes_fade(self):
        w = self.w
        w.session("home", r"printf '\033[31mred \033[38;5;244mgrey \033[0mplain\n'; exec cat")
        w.tmux("split-window", "-d", "-t", "=home:", "cat")
        w.attach("home")
        line = lambda: next(line for line in w.tmux("capture-pane", "-ep", "-t", "screen", server="out").split("\n") if "plain" in line)
        marks = lambda: w.tmux("list-panes", "-a", "-f", "#{@agents_faded}", "-F", "#{pane_id}").split()
        options = lambda: "".join(w.tmux("show-options", "-p", "-t", pane) for pane in w.tmux("list-panes", "-a", "-f", "#{!=:#{@agents_role},sidebar}", "-F", "#{pane_id}").split())
        self.see(lambda: "Recent" in w.sidebar()[0])
        before = line().partition("red")
        w.press("F8")
        self.see(lambda: len(marks()) == 2, "the panes do not fade", seconds=3)
        self.see(lambda: "38;2;6;6;6mred" in line() and "38;2;51;51;51mgrey" in line() and "38;2;102;102;102mplain" in line())
        w.press("Escape")
        self.see(lambda: not marks() and line().partition("red")[1:] == before[1:], "the colors do not come back", seconds=3)
        self.assertEqual(options(), "")
        w.press("F8")
        self.see(marks)
        w.press("q")  # this kills all sidebars
        self.see(lambda: not marks() and options() == "", "the panes stay faded without a sidebar", seconds=3)
        # a sidebar that was killed hard cannot repair, so the next one does it
        w.press("F8")
        self.see(lambda: "Recent" in w.sidebar()[0])
        w.press("F8")
        self.see(marks)
        pane = w.tmux("list-panes", "-a", "-f", "#{==:#{@agents_role},sidebar}", "-F", "#{pane_id} #{pane_pid}").split()
        w.tmux("select-pane", "-t", marks()[0], ";", "run-shell", f"pkill -KILL -P {pane[1]}; kill -KILL {pane[1]}")
        self.see(lambda: "Recent" not in w.sidebar()[0])
        w.run("sidebar-ensure", "all")
        self.see(lambda: not marks() and options() == "", "the next sidebar does not repair the panes")

    def test_many_agents(self):
        """20 agents: each switch shows a full sidebar, with the same rows."""
        w = self.w
        for i in range(20):
            w.session(f"s{i:02}", "sh -c 'claude'", "code/plain")
        self.see(lambda: len(w.agents()) == 20, seconds=25)
        # s00 is on the screen, and the current agent is never folded
        for i, agent in enumerate(sorted(w.agents(), key=w.session_of)):
            w.set_state(agent, "idle", ago=30 * DAY if 1 <= i <= 3 else 100 * i)
        w.attach("s00")
        self.see(lambda: "Recent" in w.sidebar()[0])
        for tab in ("Need", "Busy", "Jobs", "All"):
            w.press("C-s", "f")
            self.see(lambda: w.tab() == tab, f"C-s f does not go to {tab}")
        self.see(lambda: any("3 older than 2w" in line for line in w.sidebar()))
        for i in (5, 12, 19):
            w.tmux("switch-client", "-t", f"=s{i:02}")
            full = lambda: sum(1 for line in w.sidebar() if line) > 15
            self.see(full, "the sidebar stays empty")
            for _ in range(8):
                self.assertTrue(full(), "the sidebar was empty for a moment")
        self.assertEqual({r for r in w.tmux("list-panes", "-a", "-F", "#{@agents_role}#{pane_active}").split("\n") if "side" in r},
                         {"sidebar0"}, "a sidebar took the focus")

    def test_config_keys(self):
        w = self.w
        (w.home / "code/repo/a b").mkdir()
        w.session("home", "sh -c \"printf 'alpha beta\\\\nneedle\\\\n'; cat -v\"", "code/repo/a b")
        w.attach("home")
        self.see(lambda: w.sees("[home - main]"), "no branch in the status bar", 20)
        self.see(lambda: "│alpha" in w.screen(), "no sidebar")  # it moves the word
        copied = lambda: (w.home / "clipboard").read_text()
        column = w.screen().split("\n")[0].index("alpha") + 2
        w.click(column, 1, times=2)
        self.see(lambda: copied() == "alpha", "a double-click does not copy the word")
        w.press("q")
        time.sleep(0.5)
        w.press("C-s", "\\")
        index = lambda: w.tmux("display-message", "-p", "-t", "=home:", "#{pane_index} #{window_zoomed_flag}")
        start = index()
        w.press("C-h")
        self.see(lambda: index() != start, "C-h does not move")
        w.press("C-l")
        self.see(lambda: index() == start, "C-l does not move back")
        w.press("C-z")
        self.see(lambda: index().endswith("1"), "C-z does not zoom")
        w.press("C-z")
        self.see(lambda: index().endswith("0"))
        w.press("F12")
        self.see(lambda: not w.sees("[home - "), "F12 does not hide the status bar")
        w.press("C-z")
        time.sleep(0.5)
        self.assertTrue(index().endswith("0"), "after F12 the keys are not for this tmux")
        w.press("F12")
        w.press("C-s", "?")
        self.see(lambda: w.sees("IN THE SIDEBAR"), "C-s ? does not show the keys")
        w.press("Enter")
        self.see(lambda: not w.sees("IN THE SIDEBAR"))
        w.press("C-s", "K")
        self.see(lambda: w.sees("(y/n)") or w.sees("ALL agents"), "C-s K must ask first")
        w.press("n")
        time.sleep(0.5)
        self.assertIn("home", w.tmux("list-sessions"))


if __name__ == "__main__":
    unittest.main()
