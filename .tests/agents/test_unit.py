"""Logic without tmux: parsing, states, layout, notifications."""
import json
import re
import time
import unittest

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
