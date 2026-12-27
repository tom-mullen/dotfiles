"""Logic without tmux: parsing, states, layout, notifications."""
import contextlib
import fcntl
import json
import os
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import unittest
from unittest import mock

from harness import DAY, load_module

m = load_module()
NOW = time.time()
PANES = {}  # a different pane id for each place


def agent(state, session, ago, index="1.0", host="local", why="", read=0, **extra):
    return {"host": host, "pane": f"%{PANES.setdefault((session, index, host), len(PANES) + 1)}", "session": session, "index": index,
            "state": state, "since": NOW - ago, "read": read, "title": f"Title of {session} " + "long words here " * 4,
            "why": why, "id": session + index, "window": "@" + session, "active": True, "last": False, "question": "", **extra}


def rows():
    return [agent("IDLE", "zeta", DAY), agent("WAIT", "b-very-long-session-name", 53 * DAY, "10.1", why="dialog open"),
            agent("WAIT", "b-very-long-session-name", 50 * DAY, "2.1"), agent("DONE", "c", 30), agent("BUSY", "Alpha", 100),
            agent("IDLE", "old1", 20 * DAY), agent("JOBS", "old2", 30 * DAY),
            agent("IDLE", "old3", 30 * DAY, read=NOW - DAY), agent("IDLE", "m1", DAY, host="box"),
            agent("PANE", "sh", 0, id=None)]


def text(frame):
    return ["".join(part for _, part in line[3]) for line in frame]


class Base(unittest.TestCase):
    def setUp(self):
        self.replace("hosts", lambda: ["box", "far"])
        for name in ("known.json", "seen.json"):
            (m.CACHE / name).unlink(missing_ok=True)

    def replace(self, name, value):
        self.addCleanup(setattr, m, name, getattr(m, name))
        setattr(m, name, value)


class Input(Base):
    def test_a_title_cannot_reach_tmux_as_a_format(self):
        self.assertNotIn("#", m.clean("x #(touch /tmp/x) #[fg=red]"))
        self.assertEqual(m.clean("a\tb\x1b[31m"), "ab[31m")

    def test_only_known_sign_in_pages_open(self):
        find = m.SIGN_IN_URL.findall
        self.assertEqual(find(b"go https://accounts.google.com/o/oauth2/auth?x=1&y=2\r\n"),
                         [b"https://accounts.google.com/o/oauth2/auth?x=1&y=2"])
        self.assertEqual(find(b"https://accounts.google.com/o/oauth2/au"), [])  # not complete yet
        self.assertEqual(find(b"https://accounts.google.com.evil.example/ https://evil.example/ "), [])

    def test_a_bad_key_is_refused(self):
        for key in ("local|%1; rm", "-oProxyCommand=x|%1", "nohost|%1"):
            with self.assertRaises(SystemExit):
                m.find(key)

    def test_a_half_written_state_file_does_not_hide_the_others(self):
        values = dict(zip(m.PANE_FIELDS, ["%1", "s", "1", "0", "1", "1", "1", "x", "", "@1", "0", "t"]))
        output = f"\n{m.MARK}\n".join(["\t".join(values.values()), "", "1-1", '@@\n{"sessionId":"bad","tm\n@@\n\n@@\n' + json.dumps(
            {"sessionId": "ok", "tmux": "s:@1.%1", "status": "idle"}, indent=2) + "\n"])
        data = m.parse(output)
        self.assertEqual((data["rows"][0]["id"], data["torn"]), ("ok", True))

    def output(self, title="t", server="1-1", **state):
        values = dict(zip(m.PANE_FIELDS, ["%1", "s", "1", "0", "1", "1", "1", "x", "", "@1", "0", title]))
        state = {"sessionId": "a", "tmux": "s:@1.%1", "status": "idle", **state}
        return "".join(f"{part}\n{m.MARK}\n" for part in ("\t".join(values.values()), "", server)) + "@@\n" + json.dumps(state) + "\n"

    def test_work_in_a_background_session(self):
        parked = self.output(statusUpdatedAt=1000, parkedJobId="b1")
        job = "@@\n" + json.dumps({"sessionId": "b", "jobId": "b1", "status": "busy", "statusUpdatedAt": 9000}) + "\n"
        shown = lambda output: [(r["pane"], r["id"], r["status"], r["since"]) for r in m.parse(output)["rows"]]
        self.assertEqual(shown(parked + job), [("%1", "b", "busy", 9)])
        self.assertEqual(shown(parked), [("%1", "a", "idle", 1)])  # the background session ended
        self.assertEqual(shown(self.output(status="waiting", statusUpdatedAt=1000, parkedJobId="b1") + job),
                         [("%1", "a", "waiting", 1)])
        self.assertIsNone(shown(parked + job[:30] + "\n")[0][1])  # half written: collect() keeps the last one

    def test_a_title_cannot_break_the_format(self):
        data = m.parse(self.output(title=f"echo {m.MARK}"))
        self.assertEqual((data["rows"][0]["id"], data["server"]), ("a", "1-1"))

    def test_an_unknown_format_is_not_fatal(self):
        for state in ({"statusUpdatedAt": "2026-01-01T00:00:00Z"}, {"startedAt": ["x"]}):
            self.assertTrue(m.parse(self.output(**state))["torn"], state)
        self.assertFalse(m.parse(self.output(startedAt=None, name=None))["torn"])

    def test_a_state_file_from_before_the_restart_is_ignored(self):
        server = f"1-{int(NOW)}"
        self.assertIsNone(m.parse(self.output(server=server, startedAt=(NOW - 600) * 1000))["rows"][0]["id"])
        self.assertEqual(m.parse(self.output(server=server, startedAt=(NOW + 5) * 1000))["rows"][0]["id"], "a")

    def test_a_paste_is_not_a_command(self):
        rest, seen = "", []
        paste = "j\x1b[200~" + "quit dy " * 400 + "\x1b[201~k"
        for i in range(0, len(paste), 1021):
            rest, keys = m.split_keys(rest + paste[i:i + 1021])
            seen += keys
        self.assertEqual((seen, rest), (["j", "k"], ""))
        for cut in range(1, 6):  # the end mark can arrive in two parts
            rest, _ = m.split_keys("\x1b[200~quit\x1b[201~"[:-cut])
            self.assertEqual(m.split_keys(rest + "\x1b[201~"[-cut:] + "k"), ("", ["k"]))

    def test_session_names(self):
        self.assertEqual([m.session_name(*x) for x in (("a.b c", set()), ("x", {"x", "x-2"}), ("ssh-x", set()), ("--", set()),
                                                       ("a'; rm -rf", set()))], ["a-b-c", "x-3", "", "", "a---rm--rf"])

    def test_token_scopes(self):
        self.assertEqual(m.scope_name("~/code/project"), "code/project")
        for folder in ("~", "~/code", "/etc", "~/code/a b"):
            with self.assertRaises(SystemExit):
                m.scope_name(folder)


class States(Base):
    def state(self, status, since, seen, **extra):
        return m.classify({"id": "a", "status": status, "since": since, **extra}, {"baseline": 100, "read": {}, "dismissed": {}, **seen})

    def test_states(self):
        for status, since, seen, expected in (
            ("idle", 50, {}, "IDLE"), ("idle", 150, {}, "DONE"), ("shell", 150, {}, "DONE"), ("shell", 50, {}, "JOBS"),
            ("idle", 400, {"read": {"a": 500}}, "IDLE"), ("idle", 600, {"read": {"a": 500}}, "DONE"),
            ("waiting", 200, {"dismissed": {"a": 200}}, "IDLE"), ("waiting", 300, {"dismissed": {"a": 200}}, "WAIT"),
            ("busy", 1, {}, "BUSY"),
        ):
            self.assertEqual(self.state(status, since, seen), expected, (status, since, seen))
        self.assertEqual(m.classify({"id": None}, {}), "PANE")

    def test_a_question_stays_until_it_is_answered_or_dismissed(self):
        ask = {"question": "Ok?"}
        self.assertEqual(self.state("idle", NOW - 50, {"read": {"a": NOW}}, **ask), "ASKS")
        self.assertEqual(self.state("busy", NOW - 50, {}, **ask), "BUSY")
        self.assertEqual(self.state("idle", NOW - 50, {"read": {"a": NOW}, "dismissed": {"a": NOW - 50}}, **ask), "IDLE")
        self.assertNotEqual(self.state("idle", NOW - 15 * DAY, {}, **ask), "ASKS")

    def test_questions(self):
        for message, question in {
            "All done. Shall I merge both?": "Shall I merge both?",
            "Is it?\n\nYes. It is done.": "",
            "Which one?\n\n1. a\n2. b": "Which one?",
            "See https://x.example/?a=1 for `a ? b : c`": "",
            "**Do you want me to push?**": "Do you want me to push?",
            "Pick 1 accept, 2 opt-in, or 3 load?\n": "Pick 1 accept, 2 opt-in, or 3 load?",
        }.items():
            line = json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": message}]}})
            self.assertEqual(m.open_question(line), question, message)
        start = time.time()
        m.open_question(json.dumps({"message": {"content": [{"type": "text", "text": "word ` " * 20000}]}}))
        self.assertLess(time.time() - start, 0.5)
        for line in ("", "{}", "[1]", "{"):
            self.assertEqual(m.open_question(line), "")

    def test_age(self):
        self.assertEqual([m.age(time.time() - x) for x in (5, 3590, 47 * 3600, 13 * DAY + 5, 14 * DAY + 5)],
                         ["now", "59m", "47h", "13d", "2w"])
        self.assertEqual(m.age(0), "-")


class Layout(Base):
    def test_colors_without_the_focus(self):
        self.replace("run", lambda *args, **options: m.subprocess.CompletedProcess(
            args, 0, "background = #000000\nforeground = #ffffff\n" + "".join(f"palette = {i}=#{i:x}0{i:x}0{i:x}0\n" for i in range(16)), ""))
        colors = m.terminal_colors()
        self.assertEqual([colors[i] for i in ("9", "16", "196", "231", "232", "255")],
                         [(144,) * 3, (0,) * 3, (255, 0, 0), (255,) * 3, (8,) * 3, (238,) * 3])
        self.assertEqual(m.faded("", colors), "38;2;102;102;102")
        self.assertEqual(m.faded(m.GREY, colors), "38;2;66;66;66")
        self.assertEqual(m.faded(m.HERE, colors), "1;38;2;0;0;0;48;2;13;13;13")
        self.assertEqual(m.faded("1;31;7", colors), "1;38;2;0;0;0;48;2;6;6;6")
        self.assertEqual(m.faded(m.HERE, {}), "2;" + m.HERE)
        self.replace("run", lambda *args, **options: m.subprocess.CompletedProcess(args, 1, "", ""))
        self.assertEqual(m.terminal_colors(), {})

    def test_every_frame_has_the_right_size(self):
        r = rows()
        for offline in ({"far": 0}, {"far": 0, "box": NOW - 720}, {"far": NOW - 6 * DAY}):
            for height in (12, 20, 46):
                for cursor in (None, m.key_of(r[1]), m.ON_TABS):
                    for tab in m.TABS:
                        for lost in (0, 3):
                            for width in (m.ROW_WIDTH, 60):
                                frame, _ = m.sidebar_frame(r, offline, height, 5, m.key_of(r[4]), cursor, True, tab, lost, None, width)
                                lines = text(frame)
                                self.assertEqual(len(lines), height)
                                self.assertLessEqual(max(map(len, lines)), width, lines)

    def test_a_wider_sidebar_shows_more(self):
        r = rows()
        shown = lambda width: text(m.sidebar_list(r, {}, tab="Need", width=width))
        title = lambda width: next(line for line in shown(width) if "Title of b" in line)
        self.assertIn("..", title(35))
        self.assertGreater(len(title(60).partition("..")[0]), len(title(35).partition("..")[0]) + 20)
        self.assertTrue(all(len(line) == 60 for line in shown(60) if line[1:2] in m.SYMBOLS.values()))

    def test_rows_keep_their_order_when_a_state_changes(self):
        r = rows()
        order = [line[1] for line in m.sidebar_list(r, {}, tab="All")]
        self.assertEqual([line[1] for line in m.sidebar_list(r, {}, tab="All") if line[0] == "agent"][:4], [m.key_of(r[i]) for i in (4, 2, 1, 3)])
        r[3]["state"] = "IDLE"
        self.assertEqual([line[1] for line in m.sidebar_list(r, {}, tab="All")], order)

    def test_agents_of_one_session_are_below_its_name(self):
        r = rows()
        r[8].update(session="c", state="BUSY")  # the same name on another host is another session
        for tab in ("All", "Recent", "Need"):
            lines = m.sidebar_list(r, {}, tab=tab)
            at = next(i for i, line in enumerate(lines) if line[0] == "session")
            self.assertEqual([line[0] for line in lines].count("session"), 1, tab)
            shown = text(lines)[at:at + 3]
            self.assertEqual(shown[0].rstrip(), "   b-very-long-session-name")
            self.assertEqual([line[1] for line in lines[at + 1:at + 3]], [m.key_of(r[2]), m.key_of(r[1])], tab)
            self.assertTrue(all(line.startswith(" ●   Title of") for line in shown[1:]), shown)
        self.assertNotIn("session", [line[0] for line in m.sidebar_list(r[2:], {}, tab="All")])

    def test_the_inbox_is_on_top(self):
        r = rows()
        r[1]["read"] = NOW  # seen, but not answered: it stays
        lines = m.sidebar_list(r, {}, tab="Recent")
        shown = [line.strip() for line in text(lines)]
        end = shown.index("")
        self.assertEqual(shown[0], "Inbox 3")
        self.assertEqual({line[1] for line in lines[1:end] if line[0] == "agent"}, {m.key_of(r[i]) for i in (1, 2, 3)})
        keys = [line[1] for line in lines if line[0] == "agent"]
        self.assertEqual(len(keys), len(set(keys)), "an agent is shown two times")
        for one in r:
            one["state"] = "IDLE"
        self.assertFalse(any("Inbox" in line for line in text(m.sidebar_list(r, {}, tab="Recent"))))

    def test_the_offline_hosts_are_together_at_the_end(self):
        for tab in ("Recent", "Need"):
            lines = m.sidebar_list(rows(), {"box": NOW - 720, "far": NOW - 6 * DAY}, tab=tab)
            self.assertEqual([line[:2] for line in lines[-3:]], [("blank", None), ("host", "box"), ("host", "far")])
            self.assertEqual([line[0] for line in lines].count("host"), 2)
            self.assertEqual(text(lines[-2:]), [" ⊘ box: click to connect        12m", " ⊘ far: click to connect         6d"])

    def test_the_vpn_rows(self):
        states = {"off": {"up": 0, "answers": None}, "ok": {"up": NOW - 720, "answers": True},
                  "bad": {"up": NOW - 720, "answers": False}}
        for width in (m.ROW_WIDTH, 60):
            shown = text(m.vpn_lines(states, width))[1:]
            self.assertEqual({len(line) for line in shown}, {width})
            self.assertEqual([" ".join(line.split()) for line in shown],
                             ["⇄ vpn off: off, click to start", "⇄ vpn ok 12m", "⇄ vpn bad: no answer, click 12m"])
        self.assertEqual(m.vpn_lines({}), [])

    def test_the_login_rows(self):
        for width in (m.ROW_WIDTH, 60):
            shown = text(m.login_lines({"gcloud": True, "gcloud apps": False, "other": None}, width))[1:]
            self.assertEqual({m.cells(line) for line in shown}, {width})
            self.assertEqual([line.strip() for line in shown],
                             ["◆ gcloud", "◆ gcloud apps: logged out, click", "◆ other: cannot check it"])
        self.assertEqual(m.login_lines({}), [])

    def test_the_login_state(self):
        for code, output, state in ((0, "", True), (1, "Reauthentication failed. Please run:\n $ gcloud auth login", False),
                                    (1, "refreshing: HTTPSConnectionPool(host='x'): Max retries exceeded. Please run:\n $ gcloud auth login", None),
                                    (1, "Your default credentials were not found. To set up Application Default Credentials, see https://x", False),
                                    (124, "timed out", None)):
            with mock.patch.object(m, "run", lambda *_, **__: subprocess.CompletedProcess([], code, output, "")):
                self.assertIs(m.login_state("gcloud"), state, output)

    def test_the_token_of_a_login_goes_nowhere(self):
        with tempfile.TemporaryDirectory() as folder:
            fake = Path(folder) / "gcloud"
            fake.write_text(f"#!/bin/sh\necho SECRET; echo SECRET-$CLOUDSDK_CORE_DISABLE_FILE_LOGGING > {folder}/log\n")
            fake.chmod(0o755)
            with mock.patch.object(m, "PATH_PREFIX", f"PATH={folder}:$PATH; "), mock.patch.object(m, "run", wraps=m.run) as run:
                self.assertTrue(m.login_state("gcloud"))
                self.assertEqual((Path(folder) / "log").read_text(), "SECRET-1\n")  # gcloud must not log its output
                script = run.call_args[0][0]
            self.assertNotIn("SECRET", m.run(script).stdout)

    def test_damaged_logins(self):
        self.addCleanup(m.LOGIN_STATES.unlink, missing_ok=True)
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(m, "HOME", Path(folder)), mock.patch.object(m, "check_in_background"):
            self.assertEqual(m.logins(), {})
            (Path(folder) / ".config/gcloud").mkdir(parents=True)
            m.private(m.CACHE)
            for damaged in ("[]", "null", "3", "{"):
                m.LOGIN_STATES.write_text(damaged)
                self.assertEqual(m.logins(), {})
            m.LOGIN_STATES.write_text('{"gcloud": true, "old": false}')
            self.assertEqual(m.logins(), {"gcloud": True, "gcloud apps": None})

    def test_the_focus_never_hides_the_cursor(self):
        agents = [agent("IDLE", f"s{i:02}", 100, id=str(i)) for i in range(30)]
        with mock.patch.dict(os.environ, {"TMUX_PANE": "%99"}), mock.patch.object(m, "terminal_colors", lambda: None):
            for height in (24, 40):
                with mock.patch.object(m.os, "get_terminal_size", lambda *_: os.terminal_size((36, height))):
                    bar = m.Sidebar()
                    bar.rows, bar.tab, bar.save = agents, "All", lambda: None
                    for one in agents:
                        bar.top, bar.cursor, bar.focused, bar.current = 0, None, False, m.key_of(one)
                        bar.scroll_to(bar.current)
                        bar.focus(True)
                        frame = m.sidebar_frame(agents, {}, height, bar.top, bar.current, bar.cursor, width=35)[0]
                        self.assertIn(("agent", bar.cursor), [line[:2] for line in frame[1:2 + bar.space()]], (height, one["session"]))

    def test_the_steps_fit_in_a_small_popup(self):
        for columns, height in ((62, 17), (46, 12), (20, 6), (8, 3)):
            for closes in (True, False):
                steps, written = m.Steps("TITLE"), []
                steps.rows = [[f"ssh to box{i}", False, "connect to host box: timed out " + "漢字 " * 40, NOW, NOW] for i in range(6)]
                with mock.patch.object(m.os, "get_terminal_size", lambda *_: os.terminal_size((columns, height))), \
                        mock.patch.object(m.sys, "stdout") as out:
                    out.write = written.append
                    steps.draw(closes=closes)
                shown = dict(re.findall(r"\x1b\[(\d+);1H(.*?)\x1b\[K", "".join(written)))
                plain = {int(i): re.sub(r"\x1b\[[\d;]*m", "", line) for i, line in shown.items()}
                self.assertLessEqual(max(plain), height)
                self.assertLess(max(map(m.cells, plain.values())), columns)
                if height > 6:
                    self.assertIn("TITLE", plain[2])
                    self.assertIn("esc = close" if closes else "please wait", plain[max(plain)])

    def test_no_next_agent_at_the_bottom(self):
        found = rows()
        frame = m.sidebar_frame(found, {}, 40, 0)[0]
        self.assertFalse(any("Next" in line for line in text(frame)))
        self.assertEqual(len(frame), 40)
        cursor = m.key_of(found[1])
        with_cursor = m.sidebar_frame(found, {}, 40, 0, cursor=cursor)[0]
        self.assertEqual(len(with_cursor), 40)
        self.assertIn(("agent", cursor), [line[:2] for line in with_cursor[-7:]])  # the details of the chosen agent stay

    def test_the_build_server_rows(self):
        def build(name, status, since, end=0, owner=""):
            return {"name": name, "status": status, "run": name, "since": since, "end": end, "owner": owner}
        runs = [build("long-task", "running", NOW - 720, owner="sam"), *(build(f"b{i}", "failed", NOW - 7200, NOW - 7100) for i in range(2)),
                build("good", "succeeded", NOW - 9000, NOW - 3600), build("bad", "timed_out", NOW - 9000, NOW - 5400, "sam")]
        for width in (m.ROW_WIDTH, 60):
            lines = m.build_lines({"state": "on", "runs": runs}, width)
            shown = text(lines)[1:]
            self.assertEqual({m.cells(line) for line in shown}, {width})
            self.assertEqual([" ".join(line.split()) for line in shown],
                             ["▣ build server: 1 running", "❯ long-task sam 12m", "✓ good 1h", "! bad sam 1h", "! b0 1h"])
            self.assertEqual([line[1] for line in lines[1:]], [None, "long-task", "good", "bad", "b0"])
        for state, note in (("on", "on, no builds"), ("off", "off"), ("starting", "starting"), ("", "no answer")):
            self.assertEqual(text(m.build_lines({"state": state, "runs": []}))[1].strip(), f"▣ build server: {note}")
        self.assertEqual(m.build_lines({}), [])
        # Also without the focus, a build that failed does not look like a good one.
        colors = {"foreground": (200, 200, 200), "background": (0, 0, 0), **{str(i): (30 * i, 200 - 20 * i, 90) for i in range(8)}}
        self.assertEqual(len({m.faded(m.build_mark(status)[1], colors) for status in ("running", "succeeded", "failed", "cancelled")}), 4)

    def test_the_graphs_of_the_build_server(self):
        self.assertEqual(m.bars([0, 0.5, 1, 2], 2), ["  ██", "▁███"])
        self.assertEqual(m.resample([1, 3, 5, 7], 2), [2, 6])
        self.assertEqual(m.resample([1, 2], 4), [1, 1, 2, 2])
        self.assertEqual(m.resample([1, 9, 1, 1], 2, max), [9, 1])
        old, new = NOW - 90000, NOW - 3600
        minutes = ([(old + 60 * i, 0.5, 8 * 2 ** 30) for i in range(20) if i not in (5, 6)]  # a short gap
                   + [(new + 60 * i, 0.01, 30 * 2 ** 30) for i in range(60)])
        self.assertEqual([(at, len(values)) for at, values in m.uptimes(minutes[::-1])], [(old, 20), (new, 60)])
        self.assertEqual(m.uptimes([(60, 0.5, 0), (120, 0.5, 7), (180, 0.5, 0)]), [(60, [(0.5, 7)] * 3)])  # minutes without RAM data
        server = {"state": "off", "at": NOW, "runs": [
            {"name": "late", "status": "failed", "run": "2", "since": new + 3000, "end": new + 3300, "owner": "sam"},
            {"name": "early", "status": "succeeded", "run": "1", "since": new + 60, "end": 0, "owner": ""}]}
        for width in (70, 79, 130, 220):
            for height in (24, 27, 30, 45, 70):
                for chosen in (0, 1, 9):
                    rows = m.stats_screen({"cpus": 8, "ram": 32 * 2 ** 30, "minutes": minutes}, server, chosen, width, height)
                    shown = ["".join(part for _, part in row) for row in rows]
                    self.assertLessEqual(max(map(m.cells, shown)), max(width, 79))
                    self.assertLessEqual(len(shown), height, (width, height, chosen))
                    self.assertIn("on 1h 20m   idle 1h 00m  (75%, CPU below 2%)", "".join(shown))
                    self.assertEqual("late: failed, sam" in "".join(shown), chosen == 0 and height > 27)
                    self.assertIn("average 50%   highest 50%" if chosen else "average 1%   highest 1%", "".join(shown))
                    self.assertIn("esc = close", shown[-1])

    def test_the_screens_without_data(self):
        for state, waits, builds, stats in (("on", False, "No builds yet", "No data"), ("off", False, "server is off", "No data"),
                                            ("starting", False, "is starting", "No data"), ("", True, "Loading", "Loading"),
                                            ("", False, "No answer from", "No data")):
            known = {"state": state, "at": NOW, "runs": []}
            for rows, expected in ((m.builds_screen(known, None, 80, 24, "", waits), builds), (m.stats_screen(None, known, 0, 80, 24, "", waits), stats)):
                shown = text([(None, None, None, row) for row in rows])
                self.assertIn(expected, "".join(shown))
                self.assertIn("esc = close", shown[-1])
        self.assertEqual(m.current_state({"state": "on", "at": NOW - 400}), "")

    def check(self, *output, code=0):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(m, "CONF", Path(folder)):
            (Path(folder) / "answer").write_text("\n".join(output) + "\n")
            (Path(folder) / "build-server.sh").write_text(f"# host: local\ncat {folder}/answer; exit {code}\n")
            return m.check_builds()

    def test_the_answers_of_the_build_server(self):
        self.addCleanup(m.BUILDS.unlink, missing_ok=True)
        begin = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 600))
        self.assertTrue(self.check("on", f"one\trunning\tr1\t{begin}\tsam", f"two\tsucceeded\tr2\t{begin}\t\tapi\tABC-1\t{'long ' * 9000}\tbad\tnan"))
        one, two = m.known_builds()["runs"]
        self.assertEqual((one["status"], one["owner"], one["end"], one["cost"]), ("running", "sam", 0, None))
        self.assertEqual((two["ticket"], two["end"], two["cost"]), ("ABC-1", 0, None))
        self.assertLess(len(two["title"]), 301)
        for answer, code in ((("on",), 1), (("what",), 0), ((), 0)):  # no answer: keep the known data
            self.assertFalse(self.check(*answer, code=code))
            self.assertEqual(len(m.known_builds()["runs"]), 2)
        self.assertTrue(self.check("starting"))
        self.assertEqual(m.known_builds()["runs"][0]["status"], "running")
        self.assertTrue(self.check("off"))
        self.assertEqual((m.known_builds()["state"], m.known_builds()["runs"][0]["status"]), ("off", "stopped"))
        self.assertAlmostEqual(m.known_builds()["runs"][0]["end"], time.time(), delta=5)
        for damaged in ("{}", "[]", "null", "{"):
            m.BUILDS.write_text(damaged)
            self.assertEqual(m.known_builds()["runs"], [])
        self.assertEqual((m.utc("9999-12-31T23:00:00Z"), m.utc("-")), (0, 0))

    def test_an_old_answer_does_not_replace_a_new_one(self):
        self.addCleanup(m.BUILDS.unlink, missing_ok=True)
        answers = [["on", "a\trunning\tr1"], ["on", "a\tsucceeded\tr1"]]

        def slow(action):
            answer = answers.pop(0)
            time.sleep(0.5)
            return answer

        with mock.patch.object(m, "ask_build_server", slow), ThreadPoolExecutor() as pool:
            first = pool.submit(m.check_builds)
            time.sleep(0.2)
            self.assertFalse(m.check_builds(wait=False))  # the background check drops out
            self.assertTrue(first.result())
            self.assertTrue(m.check_builds())
        self.assertEqual(m.known_builds()["runs"][0]["status"], "succeeded")

    def in_terminal(self, code):
        """Run code with the module as m in a new terminal. Return its process id and the terminal."""
        pid, terminal = pty.fork()
        if not pid:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("4H", 24, 80, 0, 0))
            os.execv(sys.executable, [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(Path(__file__).parent)!r})\n"
                                      f"from harness import load_module; m = load_module()\n{code}"])
        self.addCleanup(os.close, terminal)
        return pid, terminal

    def read_until(self, terminal, word):
        seen = b""
        while word not in seen:
            self.assertTrue(select.select([terminal], [], [], 10)[0], f"no {word} in {seen}")
            seen += os.read(terminal, 4096)
        return seen

    def ended(self, pid, terminal, seconds):
        """Read the terminal too: a process waits at its end until its output is read."""
        for _ in range(int(seconds * 10)):
            if os.waitpid(pid, os.WNOHANG)[0]:
                return True
            if select.select([terminal], [], [], 0.1)[0]:
                with contextlib.suppress(OSError):
                    os.read(terminal, 4096)
        return False

    def connect(self, checks, answer):
        """Connect with a fake ssh. checks: the answers of "-O check". Return the result and the ssh commands."""
        asked = []

        def run(cmd, timeout=10, stdin=None):
            asked.append(cmd[cmd.index("-O") + 1] if "-O" in cmd else "ask")
            code = {"check": lambda: 0 if checks.pop(0) else 255, "ask": lambda: answer, "exit": lambda: 0}[asked[-1]]()
            return subprocess.CompletedProcess(cmd, code, "", "")

        def start(cmd, **_):
            asked.append("start")
            return subprocess.CompletedProcess(cmd, 0)

        with mock.patch.object(m, "run", run), mock.patch.object(m.subprocess, "run", start):
            return m.connect("box")[0], asked

    def test_only_a_dead_connection_is_replaced(self):
        self.assertEqual(self.connect([True], 0), (True, ["check", "ask"]))
        self.assertEqual(self.connect([True, True], 255), (True, ["check", "ask", "check"]))  # too many sessions
        self.assertEqual(self.connect([True, True], 124), (True, ["check", "ask", "exit", "start", "check"]))  # no answer
        self.assertEqual(self.connect([True, False, True], 255), (True, ["check", "ask", "check", "exit", "start", "check"]))
        m.private(m.SOCKETS)
        socket_file = m.SOCKETS / "cm-box"
        socket_file.touch()  # ssh crashed
        self.assertEqual(self.connect([False, True], 0), (True, ["check", "start", "check"]))
        self.assertFalse(socket_file.exists())

    def test_the_reason_of_a_failure(self):
        def start(cmd, stderr=None, **_):
            stderr.write("Warning: something\nssh: connect to host box port 22: Can't assign requested address\nConnection closed by UNKNOWN port 65535\n")
            return subprocess.CompletedProcess(cmd, 255)

        with mock.patch.object(m, "connected", lambda host: False), mock.patch.object(m.subprocess, "run", start):
            self.assertEqual(m.connect("box"), (False, "connect to host box port 22: Can't assign requested address"))

    def test_two_connects_at_once_run_one_after_the_other(self):
        busy, most = [], []

        def slow(host):
            busy.append(host)
            most.append(len(busy))
            time.sleep(0.2)
            busy.pop()
            return True

        with mock.patch.object(m, "open_connection", slow), ThreadPoolExecutor() as pool:
            self.assertEqual(list(pool.map(m.connect, ["box", "box", "box"])), [True] * 3)
        self.assertEqual(most, [1, 1, 1])

    def test_the_steps(self):
        pid, terminal = self.in_terminal("""import time
steps = m.Steps("TITLE")
print(steps.run({"first": lambda: (True, "fine")}))
print(steps.run({"ssh second": lambda: (False, "Can't assign requested address " + "long " * 30 + "END"), "third": lambda: 1 / 0}))
print("KEY", steps.end(False, v="more"))
steps.run({"slow": lambda: time.sleep(60)})""")
        seen = self.read_until(terminal, b"v = more")
        for word in (b"fine", b"END", b"no free network ports", b"ZeroDivisionError"):
            self.assertIn(word, seen)
        time.sleep(0.3)
        os.write(terminal, b"xv")
        self.read_until(terminal, b"KEY v")
        self.read_until(terminal, b"slow")
        os.write(terminal, b"\x1b")
        self.assertTrue(self.ended(pid, terminal, 5), "escape waits for the step")

    def test_an_earlier_key_does_not_close_a_message(self):
        pid, terminal = self.in_terminal("import time; print('READY', flush=True); time.sleep(0.8); m.pause()")
        self.read_until(terminal, b"READY")
        os.write(terminal, b"\n")
        self.read_until(terminal, b"esc = close")
        self.assertFalse(self.ended(pid, terminal, 0.7), "the earlier key closed it")
        os.write(terminal, b"\x1b")
        self.assertTrue(self.ended(pid, terminal, 5))

    def test_a_popup_that_tmux_closes_leaves_no_check(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "build-server.sh").write_text(f"# host: local\nsleep 60 & echo $! > {folder}/$1.pid; echo STARTED; wait\n")
            pid, terminal = self.in_terminal(f"from pathlib import Path; m.CONF = Path({folder!r}); m.CACHE = Path({folder!r})\n"
                                             f"m.BUILDS, m.BUILD_STATS = m.CACHE / 'b.json', m.CACHE / 's.json'; m.BuildPopup().run()")
            self.read_until(terminal, b"Loading")
            pids = [Path(folder) / f"{action}.pid" for action in ("list", "stats")]
            for _ in range(50):
                if all(p.exists() and p.read_text().strip() for p in pids):
                    break
                time.sleep(0.1)
            children = [p.read_text().strip() for p in pids]
            os.kill(pid, signal.SIGTERM)
            self.assertTrue(self.ended(pid, terminal, 5))
            time.sleep(0.5)
            self.assertEqual([c for c in children if not subprocess.run(["ps", "-p", c], capture_output=True).returncode], [])

    def test_a_check_that_is_too_slow_leaves_no_process(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(m, "CONF", Path(folder)):
            (Path(folder) / "build-server.sh").write_text(f"# host: local\nsleep 60 & echo $! > {folder}/pid; wait\n")
            self.assertEqual(m.ask_build_server("list", 0.7), [])
            pid = int((Path(folder) / "pid").read_text())
            for _ in range(30):
                time.sleep(0.1)
                if subprocess.run(["ps", "-p", str(pid)], capture_output=True).returncode:
                    return
            self.fail("the child still runs")

    def build(self, i, **more):
        return {"name": f"task-{i}", "status": "succeeded", "run": str(i), "since": NOW - 3600 * (i + 1), "end": NOW - 3600 * i,
                "owner": "", "project": "some-api", "ticket": f"ABC-{i}", "title": f"Title {i} " + "long " * 40, "cost": 1.5, **more}

    def test_the_table_of_the_builds(self):
        build = self.build
        runs = [build(0), build(1, status="failed", ticket="", title=""), build(2, status="running", end=0, cost=None, owner="sam"),
                *(build(i) for i in range(3, 60))]
        runs.append({k: build(60)[k] for k in ("name", "status", "run", "since", "owner")})  # from an older file
        for width in (79, 110, 145, 220):
            for height in (24, 42, 70):
                for run, expected in ((None, "ABC-2 "), ("30", "ABC-30"), ("60", "task-60"), ("gone", "ABC-2 ")):
                    rows = m.builds_screen({"state": "on", "at": NOW, "runs": runs}, run, width, height)
                    shown = text([(None, None, None, row) for row in rows])
                    self.assertLessEqual(max(m.cells(line) for line in shown if "   task " not in line and "Last 7" not in line), width)
                    self.assertLessEqual(len(shown), height)
                    here, = ["".join(part for _, part in row) for row in rows if row and all(m.CHOSEN in style for style, _ in row)]
                    self.assertIn(expected, here)
                    self.assertEqual(m.cells(here), width)
        shown = text([(None, None, None, row) for row in m.builds_screen({"state": "on", "at": NOW, "runs": runs}, None, 145, 70)])
        table = [line for line in shown if "ABC-" in line or "task-1 " in line]
        self.assertRegex(table[0], r"❯ .* ABC-2 +Title 2 .* sam +3h 00m *$")
        self.assertRegex(table[1], r"✓ .* ABC-0 +Title 0 .* you +1h 00m +\$1.50 *$")
        self.assertRegex(table[2], r"! .* - +task-1 .* you +1h 00m +\$1.50 *$")
        self.assertIn("61 builds   1 running   59 succeeded   1 failed   $88   by you 60, sam 1", "".join(shown))
        self.assertIn("  Running now   1 build", shown)

    def test_the_builds_are_in_groups(self):
        noon = m.datetime.datetime.combine(m.datetime.date.today(), m.datetime.time(12)).timestamp()
        with mock.patch.object(m.time, "time", return_value=noon):
            runs = [self.build(i, since=noon - hours * 3600) for i, hours in enumerate((1, 2, 14, 50))]
            groups = [m.group_of(r) for r in m.in_order(runs + [self.build(9, since=noon - 90000, status="running")])]
        self.assertEqual(groups[:4], ["Running now", "Today", "Today", "Yesterday"])
        self.assertRegex(groups[4], r"^\w+ \d\d \w+$")

    def test_the_cursor_stays_on_its_build(self):
        popup = m.BuildPopup()
        popup.known = {"state": "on", "runs": [self.build(i) for i in range(1, 5)]}
        popup.move(1)
        self.assertEqual(popup.run_id, "2")
        popup.known["runs"].append(self.build(0))  # a new one comes
        popup.move(0)
        self.assertEqual(popup.run_id, "2")
        popup.move(-10)
        self.assertEqual(popup.run_id, "0")
        popup.move(99)
        self.assertEqual(popup.run_id, "4")

    def test_wide_characters_have_two_columns(self):
        r = rows()[:1]
        r[0]["session"] = "漢字" * 9
        line, = text(m.sidebar_list(r, {}, tab="Recent"))
        self.assertEqual(m.cells(line), m.ROW_WIDTH)
        self.assertTrue(line.endswith("  24h"), line)
        self.assertEqual(m.cells(m.cut("漢" * 20, 9)), 8)

    def test_a_single_agent_has_only_the_session_name(self):
        r = rows()[3:4]
        r[0]["state"] = "IDLE"
        for here in (None, m.key_of(r[0])):
            line, = text(m.sidebar_list(r, {}, current=here, tab="Recent"))
            self.assertIn(r[0]["session"], line)
            self.assertNotIn("Title", line)
            self.assertEqual(len(line), m.ROW_WIDTH)

    def test_one_shown_agent_of_a_larger_session_has_its_title(self):
        r = rows()[1:3]
        r[0]["state"] = "BUSY"
        name, title = text(m.sidebar_list(r, {}, tab="Busy"))
        self.assertIn(r[0]["session"], name)
        self.assertIn("Title of", title)

    def test_tabs(self):
        r = rows()
        keys = lambda tab: [line[1] for line in m.sidebar_list(r, {}, tab=tab) if line[0] == "agent"]
        self.assertEqual(len(keys("Need")), 3)
        self.assertEqual(keys("Busy"), [m.key_of(r[4])])
        self.assertEqual(keys("Recent")[:4], [m.key_of(r[i]) for i in (3, 2, 1, 4)])  # first the inbox
        many = [dict(r[i % 5], state=s) for i, s in enumerate(["WAIT"] * 12 + ["BUSY"] * 14 + ["JOBS"] * 13)]
        labels = m.tab_labels(many, {})
        self.assertLessEqual(labels[-1][3], m.ROW_WIDTH)
        self.assertTrue(all(a[3] < b[2] for a, b in zip(labels, labels[1:])))

    def test_old_quiet_agents_are_folded(self):
        shown = " ".join(text(m.sidebar_list(rows(), {}, tab="All")))
        self.assertIn("2 older than 2w", shown)
        self.assertNotIn("old1", shown)
        self.assertIn("old3", shown)  # old, but read lately

    def test_the_same_style_for_the_current_agent_and_the_current_tab(self):
        r = rows()
        here, other = m.key_of(r[4]), m.key_of(r[0])
        style = lambda frame, key: next(line[3][0][0] for line in frame if line[1] == key)
        tab = lambda frame: next(s for s, label in frame[0][3] if label == "All")
        frame, _ = m.sidebar_frame(r, {}, 46, 0, here, other, tab="All")
        self.assertEqual((style(frame, here), tab(frame), style(frame, other)), (m.HERE, m.HERE, m.CURSOR))
        frame, _ = m.sidebar_frame(r, {}, 46, 0, here, m.ON_TABS, tab="All")
        self.assertEqual(tab(frame), m.CURSOR)

    def test_the_symbol_key_is_always_the_last_line(self):
        frame, _ = m.sidebar_frame(rows(), {}, 20, 5)
        self.assertEqual([line.strip() for line in text(frame)[-4:-1]], ["", "C-s ?  shortcuts", ""])
        self.assertEqual(text(frame)[-1].split(), [x for s, word in m.LEGEND.items() for x in (m.SYMBOLS[s], word)])

    def test_next_goes_through_all_and_skips_offline_hosts(self):
        r, current, visited = rows(), None, []
        for _ in range(4):
            current = m.key_of(m.next_agent(r, {}, current))
            visited.append(current)
        self.assertEqual((len(set(visited[:3])), visited[3]), (3, visited[0]))
        self.assertIsNone(m.next_agent([dict(r[3], host="box")], {"box": 0}, None))


class Restore(Base):
    def poll(self, server, *ids, started=None):
        m.remember("local", {"server": server, "started": started or time.time(), "rows": [
            {"id": i, "session": "s", "index": "1.0", "cwd": "/x", "title": "T", "since": NOW, "status": "idle"} for i in ids]})

    def test_a_poll_from_before_a_close_does_not_remove_the_entry(self):
        self.poll("1", "a")
        before = time.time()
        with m.known_agents() as state:
            state["local"]["lost"]["a"] = {**state["local"]["agents"].pop("a"), "why": "closed", "at": time.time() + 0.01}
        self.poll("1", "a", started=before)
        self.assertEqual(self.lost(), ["a"])

    def test_state_files_are_private(self):
        self.poll("1", "a")
        self.assertEqual(m.CACHE.stat().st_mode & 0o777, 0o700)

    def lost(self):
        return sorted(i for _, i, _ in m.lost_agents())

    def setUp(self):
        super().setUp()
        self.replace("KNOWN", m.CACHE / "known.json")

    def test_a_new_server_means_that_the_old_agents_are_lost(self):
        self.poll("1", "a", "b", "c")
        self.poll("1", "a", "b")
        state = json.loads(m.KNOWN.read_text())
        state["local"]["agents"]["c"]["gone"] -= 300  # c ended long before
        m.KNOWN.write_text(json.dumps(state))
        self.poll("1", "a")  # b ended just before the restart
        self.assertEqual(self.lost(), [])
        self.poll("2")
        self.assertEqual(self.lost(), ["a", "b"])
        self.poll("2", "a")
        self.assertEqual(self.lost(), ["b"])


class FreshRow(Base):
    def test_old_or_unreadable_data_is_not_fresh(self):
        row = {"id": "a", "pane": "%1", "status": "idle"}
        for data in ({"at": NOW - 5, "torn": False, "rows": [row]}, {"at": time.time() + 9, "torn": True, "rows": [row]}, None):
            self.replace("collect", lambda host: data)
            self.assertIsNone(m.fresh_row("local|%1"), data)
        self.replace("collect", lambda host: {"at": time.time() + 9, "torn": False, "rows": [row]})
        self.assertEqual(m.fresh_row("local|%1")["host"], "local")


class Notifications(Base):
    def test_once_per_change_and_only_without_the_focus(self):
        focused = False
        self.replace("terminal_focused", lambda: focused)
        new, old = dict(rows()[3], since=time.time() - 5), rows()[1]
        self.assertEqual([r["id"] for r in m.news([new, old], {})], [new["id"]])
        self.assertEqual(m.news([new, old], {}), [])
        new["since"] += 1
        focused = True
        self.assertEqual(m.news([new], {}), [])
        focused = False
        self.assertEqual(m.news([new], {}), [])

    def test_a_title_cannot_add_control_characters(self):
        text = m.notification([dict(rows()[3], session="a;b", title="x\x07\x1b]0;evil")])
        self.assertTrue(re.fullmatch(r"\x1bPtmux;\x1b\x1b\]777;notify;[^;\x07\x1b]+;[^;\x07\x1b]+\x07\x1b\\", text), repr(text))


if __name__ == "__main__":
    unittest.main()
