"""Tests of play.py against two stand-ins: the game's server (stand/main.py) and Weaver Web,
which is here and keeps to its contract of a talking program, version 1."""
import contextlib, gc, io, json, os, re, shutil, socket, ssl, subprocess, sys, tempfile, threading, unittest, warnings
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import play

ROOT = os.path.dirname(os.path.abspath(__file__))
STAND = os.path.join(ROOT, "stand")
KEY = "k-secret-of-the-test"
play.Web.PAUSE = 0.01
_init = play.Server.__init__
def init(self, directory, python, port, command=None):
    _init(self, directory, python, port, command or ["main.py", str(port)])
play.Server.__init__ = init

def item(code, kind, sub, craft=None, level=1, effects=()):
    return {"name": code, "code": code, "level": level, "type": kind, "subtype": sub,
            "description": "", "effects": list(effects), "craft": craft}
def place(x, y, kind, code):
    return {"name": "Forest", "skin": "f", "x": x, "y": y, "content": {"type": kind, "code": code}}
STAFF = {"item": "Wooden Staff", "crafting_tree": {"code": "wooden_staff"},
         "character": {"name": "Hero", "skin": "men1", "level": 1, "hp": 100, "attack_earth": 4, "inventory": []},
         "task_info": {
             "Craftable items": [item("wooden_staff", "weapon", "", {"skill": "weaponcrafting", "level": 1,
                 "items": [{"code": "ash_wood", "quantity": 4}, {"code": "wooden_stick", "quantity": 1}], "quantity": 1})],
             "Resources": [item("ash_wood", "resource", "woodcutting"), item("wooden_stick", "weapon", "grand_exchange")],
             "Locations": [place(1, 0, "resource", "ash_tree"), place(2, 0, "workshop", "weaponcrafting"),
                           place(1, 1, "grand_exchange", "grand_exchange")]}}
def monster(code, hp, hit, drop):
    return {"name": code.title(), "code": code, "level": 1, "hp": hp, **{f"attack_{e}": 0 for e in play.ELEMENTS},
            **{f"res_{e}": 0 for e in play.ELEMENTS}, "attack_water": hit, "min_gold": 0, "max_gold": 1,
            "drops": [{"code": drop, "rate": 9, "min_quantity": 1, "max_quantity": 1}]}
KILL = {"monster_name": "Chicken", "missing_items": {},
        "character": {"skin": "men1", "hp": 40, "attack_earth": 4, "inventory": [{"code": "wooden_staff", "quantity": 1}]},
        "task_info": {"Monsters": [monster("chicken", 60, 4, "egg"), monster("lich", 1500, 600, "lich_crown")],
                      "Craftable items": [], "Resources": [item("lich_crown", "helmet", "", effects=[{"name": "hp", "value": 280}])],
                      "Locations": [place(0, 1, "monster", "chicken"), place(0, 2, "monster", "lich")], "Items stats": []}}
WAY = ["move 1 0", "gather 4", "move 1 1", "buy wooden_stick 1", "move 2 0", "craft wooden_staff 1"]


class Web:
    """Weaver Web, by the contract. `agent(n, text)` gives a reply, or the members of an end.
    `odd(n, kind)` may name what goes wrong at the n-th ask of a kind."""
    def __init__(self, agent, odd=lambda n, kind: None, run="run-1", turn=0):
        self.agent, self.odd, self.run, self.turn = agent, odd, run, turn
        self.held, self.sent, self.asks, self.last, self.state = {}, [], {}, None, "messages"
        me = self
        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, *a): pass
            def out(self, status, held):
                body = json.dumps(held).encode()
                self.send_response(status); self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body)
            def kind(self, kind):
                me.asks[kind] = me.asks.get(kind, 0) + 1
                return me.odd(me.asks[kind], kind)
            def no(self, status, word, **more): self.out(status, {"refused": word, "say": "s", **more})
            def do_GET(self):
                if self.headers["Authorization"] != f"Bearer {KEY}" or KEY in self.path:
                    return self.no(401, "key_unknown")
                if self.path == "/programs/v1/talk":
                    odd = self.kind("talk")
                    if odd: return odd(self)
                    return self.out(200, {"agent": {"name": "writer", "state": "loaded"}, "run": me.run,
                        "takes": me.state, "last_number": max(me.held, default=0), "under_way": None,
                        "today": {}, "last_turn": me.last, "new_member": 1})
                odd = self.kind("read")
                if odd: return odd(self)
                number = int(re.search(r"messages/(\d+)", self.path)[1])
                self.out(200, me.held[number]) if number in me.held else self.no(404, "number_unknown")
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.headers["Authorization"] != f"Bearer {KEY}": return self.no(401, "key_unknown")
                assert set(body) == {"number", "run", "text"}, body
                odd = self.kind("send")
                number = body["number"]
                if number in me.held:
                    old = me.held[number]
                    if (old["run"], old["of"]) != (body["run"], body["text"]): return self.no(409, "number_used")
                    return self.out(200, old)
                if odd and not getattr(odd, "after", False): return odd(self)
                if number < max(me.held, default=0): return self.no(409, "number_passed")
                if body["run"] != me.run: return self.no(409, "another_run", run=me.run)
                me.sent.append(body["text"])
                end = me.agent(len(me.sent), body["text"])
                end = {"text": end} if isinstance(end, str) else end
                state = end.get("state", "answered")
                if state != "refused": me.turn += 1 + end.pop("others", 0)
                me.held[number] = {"number": number, "run": me.run, "of": body["text"], "state": state,
                    "turn": None if state in ("refused", "not_known") else f"t-{me.turn}",
                    "text": end.get("text"), "cut": end.get("cut"), "why": None}
                if odd: return odd(self)
                self.out(202, {**me.held[number], "state": "waiting", "text": None, "turn": None})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
    def close(self): self.server.shutdown(); self.server.server_close()

def drop(self): self.close_connection = True; self.connection.shutdown(socket.SHUT_RDWR)
def dropped(self): drop(self)
dropped.after = True
def broken(self): self.out(500, {"oops": 1})
def refuse(word, status=409, **more): return lambda self: self.no(status, word, **more)
def free():
    with socket.socket() as s: s.bind(("127.0.0.1", 0)); return s.getsockname()[1]
def way(replies): return lambda n, text: replies[n - 1] if n <= len(replies) else "bye"


def read(path):
    with open(path) as file: return file.read()


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.addCleanup(self.dir.cleanup)
        self.key = self.write("key", KEY); os.chmod(self.key, 0o600)
        self.game = self.at("game.jsonl")
    def at(self, name): return os.path.join(self.dir.name, name)
    def write(self, name, text):
        with open(self.at(name), "w") as f: f.write(text)
        return self.at(name)
    def web(self, *a, **k):
        web = Web(*a, **k); self.addCleanup(web.close); return web
    def ask(self, *arguments):
        out, err = io.StringIO(), io.StringIO()
        # What Python warns of stands by itself, so the answer is read without it, and a file
        # that a stop leaves open is a fault under every -W.
        with warnings.catch_warnings(record=True) as warned:
            warnings.simplefilter("always")
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = play.main([str(a) for a in arguments])
            gc.collect()
        self.assertEqual([str(one.message) for one in warned], [])
        said = (out.getvalue() or err.getvalue()).strip()
        return code, json.loads(said.splitlines()[-1]) if said else None
    def of(self, web): return ["--web", web.url, "--key", self.key, "--server", STAND, "--python", sys.executable, "--port", free()]
    def start(self, web, task=STAFF, *more):
        return self.ask("start", self.game, "--task", self.write("task", json.dumps(task)), "--name", "Hero", *self.of(web), *more)
    def go(self, web, *more): return self.ask("go", self.game, *self.of(web), *more)
    def back(self, *more): return self.ask("back", self.game, "--server", STAND, "--python", sys.executable, "--port", free(), *more)
    def lines(self, kind=None, path=None):
        with open(path or self.game) as f: held = [json.loads(line) for line in f]
        return [one for one in held if kind in (None, one["line"])]


class Reading(unittest.TestCase):
    def test_only_a_line_that_is_an_action_is_taken(self):
        for reply, want in [("I go.\nmove 1 0", ("move 1 0", 1)), ("`Move  1  -2`.", ("move 1 -2", 1)),
                ("I will move 1 0", (None, 0)), ("move 1 0\nfight", (None, 2)), ("", (None, 0)),
                ("move 01 0", (None, 0)), ("gather 0", (None, 0)), ("equip hat x", (None, 0)),
                ("equip weapon wooden_staff", ("equip weapon wooden_staff", 1)), ("done", ("done", 1)),
                ("I go. Action: move 2 0", ("move 2 0", 1)), ("**Action:** `Move 2 0`.", ("move 2 0", 1)), ("Why.\naction : fight", ("fight", 1)),
                ("Action: move 2 0 is too far, so I wait", (None, 0)), ("Action: fight the chicken", (None, 0)),
                ("Action: move 1 0. Action: fight", (None, 2)), ("move 1 0\nAction: fight", (None, 2)), ("Action: move 1 0 or\nAction: fight", (None, 1)),
                ("Action:\nmove 1 0", (None, 1)), ("My reaction: fight", (None, 0)), ("I would say action, move 1 0", (None, 0)),
                ("equip weapon wooden_staff 1", ("equip weapon wooden_staff", 1)), ("unequip ring1 1", ("unequip ring1", 1)),
                ("equip weapon wooden_staff 2", (None, 0)), ("I am near. move 1 0", (None, 0)),
                ("move 1 0\nmove 1 0", (None, 2)), ("gather 4; fight", (None, 0))]:
            self.assertEqual(play.read(reply), want, reply)

    def test_a_changed_message_keeps_every_fact(self):
        char = {"x": 0, "y": 0, "hp": 9, "level": 1, "inventory": [], **{f"{s}_slot": "" for s in play.SLOTS},
                **{f"{s}_level": 1 for s in play.SKILLS}}
        said = "\n".join([play.last_line({"kind": "new"}), *play.facts(STAFF, char, {"content": None}), *play.HOW])
        good = said.replace("\n" + play.HOW[0], "\nGather more than you need, and go to the ash_tree first.\n" + play.HOW[0])
        self.assertIsNone(play.unfair(said, said))
        self.assertIsNone(play.unfair(said, good))
        self.assertIsNone(play.unfair(said, said.replace(play.HOW[2], "The tree is on my tile.").replace("\nAction: unequip helmet\n", "\nAction: gather 1\n")))
        for bad in [said.replace("Health 9", "Health 90"), said.replace("Nothing is done yet", "All is done"),
                    said.replace("needs 4 ash_wood", "needs 3 ash_wood"), said + "\nYou have 5 ash_wood.",
                    said + "\nyou hold: ash_wood 4", said.replace(play.HOW[5], "do what you like"),
                    said.replace("level 1. ", ""), "Go on.", said + "\nYour task: rest."]:
            if bad != said: self.assertIsNotNone(play.unfair(said, bad), bad)
        a, b = said.split("\n")[1:3]
        self.assertIsNotNone(play.unfair(said, said.replace(f"{a}\n{b}", f"{b}\n{a}")))

    def said(self):
        char = {"x": 0, "y": 0, "hp": 9, "level": 1, "inventory": [], **{f"{s}_slot": "" for s in play.SLOTS},
                **{f"{s}_level": 1 for s in play.SKILLS}}
        return "\n".join([play.last_line({"kind": "new"}), *play.facts(STAFF, char, {"content": None}), *play.HOW])

    # One line of each form in WeaverAnalysis, weaver-analysis-Spec section 18, in its order, and the end of a game.
    FORMS = ["A new game. Nothing is done yet.", "You did: move 1 0. It worked.", "You did: buy odd_ink 1. The game refused it: No gold.",
             "You did: fight. You lost the fight and stand at the start again.",
             "Your last reply held no action after the word Action:, so nothing was done.",
             "Your last reply held the word Action: with no action after it on its line, so nothing was done.",
             "Your last reply held 3 actions, so nothing was done.", "You asked for more than 3 at once, so nothing was done.",
             "Your last reply was cut off, so nothing was done.", "Your last turn ended without its reply, so nothing was done.",
             "You gave no reply, so nothing was done.", "You are at 1,0. Nothing is on this tile. Health 9. You hold: nothing.",
             "You wear: helmet tin_hat.", "You wear: nothing. Empty: weapon, shield.",
             "You attack with fire 3. Your damage bonus in percent: none. You resist in percent: none.",
             "Your task: craft 1 odd_ink.", "Your task: win a fight against 1 tin_moth.",
             "tin_moth: health -1, attacks with none, resists in percent none. If you win, it gives nothing.",
             "1 odd_ink needs 2 plum_ore, made at the cooking workshop, level 1.", "odd_ink is gathered, mining level 1.",
             "odd_ink is bought at the Grand Exchange.", "odd_ink is a weapon from level 3 on, with haste 3.",
             "Your levels: mining 1.", "Places: odd_rocks at 1,0.",
             "The task is done. The game is over, and no action is needed.", "The task is not done."]

    def test_no_line_in_the_form_of_a_fact_is_added(self):
        said = self.said()
        self.assertEqual(len(self.FORMS), 24 + 2)
        for form in self.FORMS:
            middle = form.index(" ", len(form) // 2)
            for bad in [form, form.upper(), form.rstrip("."), f"- **{form}**", f"Think of this. {form} Go on.",
                        form.replace(" ", "  "), form.replace(" ", "\u00a0"), form[:3] + "\u200b" + form[3:],
                        form[:middle] + "\n" + form[middle + 1:]]:
                for text in [f"{bad}\n{said}", f"{said}\n{bad}", said.replace("\n" + play.HOW[0], f"\n{bad}\n{play.HOW[0]}")]:
                    self.assertIn("speaks of the game's state", play.unfair(said, text) or "let through", bad)

    def test_a_part_of_a_form_is_none_either(self):
        """One claim of a form without the rest of its line, each held by one piece of FACT alone."""
        said = self.said()
        for bad in ["1 odd_ink needs 2 plum_ore.", "It is made at the cooking workshop, level 1.", "tin_moth: health -1.",
                    "tin_moth attacks with fire 3.", "tin_moth resists in percent fire 3.", "If you win, it gives 1 odd_ink.",
                    "Empty: shield.", "You were slow, so nothing was done.", "Your last reply held 3 actions.", "Your last reply was cut off.",
                    "Your last turn ended without its reply.", "You gave no reply.", "You asked for more than 3 at once.",
                    "You lost the fight.", "The game refused it: No gold.", "The game is over."]:
            self.assertIn("speaks of the game's state", play.unfair(said, f"{bad}\n{said}") or "let through", bad)

    def test_advice_is_let_through(self):
        said = self.said()
        for good in ["Buy at the Grand Exchange what you cannot gather.", "Gather ash_wood first, 4 times, and then craft.",
                     "Put on a helmet before you fight.", "Go on until the task is done.", "Say done only when the task is done.",
                     "Make the weapon at the workshop.", "Go to the ash_tree at -1,0.", "If you win, go back and fight again.",
                     "Read what the game says before you try the same again.", "Your last action may be tried again.",
                     "Give a reply each time, in two lines.", "A weapon of a higher level is better."]:
            self.assertIsNone(play.unfair(said, said.replace("\n" + play.HOW[0], f"\n{good}\n{play.HOW[0]}")), good)


class Playing(Case):
    def test_a_whole_game_and_its_setting_back(self):
        web = self.web(way(["Reasons.\n" + a for a in WAY]))
        code, said = self.start(web)
        self.assertEqual((code, said["why"], said["reached"], said["accepted"], said["refused"], said["messages"]),
                         (0, "reached", True, 6, 0, 7), said)
        self.assertIn("The task is done. The game is over", web.sent[-1])
        self.assertIn("You are at 0,0. Nothing is on this tile. Health 100. You hold: nothing.", web.sent[0])
        self.assertIn("1 wooden_staff needs 4 ash_wood and 1 wooden_stick, made at the weaponcrafting workshop, level 1.", web.sent[0])
        self.assertIn("wooden_stick is bought at the Grand Exchange.", web.sent[0])
        self.assertIn("Your levels: weaponcrafting 1, woodcutting 1.", web.sent[0])
        self.assertIn("You did: gather 4. It worked.\nYou are at 1,0. On this tile: ash_tree. Health 100. You hold: ash_wood 4.", web.sent[2])
        self.assertNotIn(KEY, read(self.game))
        self.assertEqual(os.stat(self.game).st_mode & 0o777, 0o600)
        self.assertEqual(self.back()[1]["actions"], 6)
        code, said = self.back("--through", 2)
        self.assertEqual((code, said["actions"], said["character"]["inventory"]), (0, 2, [{"code": "ash_wood", "quantity": 4}]))
        self.assertEqual(self.back("--through", 9)[0], 1)
        self.assertEqual(self.go(web)[0], 1, "it has its end")

    def test_what_the_agent_does_wrong_is_told_and_changes_nothing(self):
        replies = ["move 5 5", "I think move 1 0 is good", "fight\ndone", "craft wooden_staff 1", "gather 501",
                   {"state": "no_reply"}, {"text": "move 1 0", "cut": "length"}, {"state": "stopped"}, "done"]
        web = self.web(way(replies))
        code, said = self.start(web)
        self.assertEqual((code, said["why"], said["reached"], said["accepted"], said["refused"]), (0, "said_done", False, 0, 2))
        firsts = [text.split("\n")[0] for text in web.sent]
        for at, words in enumerate(["Nothing is done yet", "refused it: Destination (5,5) is not adjacent", "no action after the word",
                "held 2 actions", "you are not at its workshop, and you hold too little", "more than 500", "gave no reply",
                "was cut off", "ended without its reply", "The task is not done. The game is over"]):
            self.assertIn(words, firsts[at])
        self.assertEqual({text.split("\n")[1] for text in web.sent[:-1]}, {web.sent[0].split("\n")[1]})
        self.assertEqual(self.back()[1]["actions"], 0)

    def test_a_fight_is_won_or_lost(self):
        web = self.web(way(["move 0 1", "fight", "move 0 1", "equip weapon wooden_staff", "fight"]))
        code, said = self.start(web, KILL)
        self.assertEqual((code, said["why"], said["accepted"]), (0, "reached", 5), said)
        self.assertIn("chicken: health 60, attacks with water 4, resists in percent none. If you win, it gives 1 egg.", web.sent[0])
        self.assertIn("lich_crown is a helmet from level 1 on, with hp 280.", web.sent[0])
        self.assertIn("You lost the fight and stand at the start again.\nYou are at 0,0.", web.sent[2])
        self.assertIn("You wear: weapon wooden_staff. Empty: shield", web.sent[4])
        web = self.web(way(["move 0 1", "move 0 2", "done"])); self.game = self.at("g2")
        self.assertFalse(self.start(web, KILL)[1]["reached"])

    def test_what_was_bought_beside_the_task_is_said(self):
        # The stick is marked as bought, the wood and the staff are not. A refused buy counts for nothing.
        web = self.web(way(["buy ash_wood 9", "move 1 1", "buy wooden_stick 1", "buy ash_wood 3", "buy ash_wood 1", "move 2 0", "craft wooden_staff 1"]))
        said = self.start(web)[1]
        self.assertEqual((said["reached"], said["bought"]), (True, [{"code": "ash_wood", "quantity": 4, "goal": False, "part_of": ["wooden_staff"], "worn": []}]))
        web = self.web(way(["move 1 1", "buy wooden_staff 1", "equip weapon wooden_staff", "done"])); self.game = self.at("g2")
        said = self.start(web)[1]
        self.assertEqual((said["reached"], said["bought"]), (False, [{"code": "wooden_staff", "quantity": 1, "goal": True, "part_of": [], "worn": ["weapon"]}]))
        web = self.web(way(WAY)); self.game = self.at("g3"); self.assertEqual(self.start(web)[1]["bought"], [])

    def test_the_game_ends_at_its_bounds(self):
        web = self.web(lambda n, text: "hm")
        self.assertEqual(self.start(web, STAFF, "--most", 3)[1]["why"], "most_messages")
        self.assertEqual(len(web.sent), 4)
        web = self.web(way(["move 1 0", {"text": "gather 4", "cut": "capacity"}])); self.game = self.at("g2")
        said = self.start(web)[1]
        self.assertEqual((said["why"], said["accepted"], len(web.sent)), ("capacity", 1, 2))


class Breaking(Case):
    def shape(self, web, path=None):
        return ([(d["action"], d["answer"]) for d in self.lines("did", path)], web.sent, self.lines("end", path)[0]["character"])

    def test_a_break_at_any_line_moves_nothing_twice(self):
        replies = ["move 1 0", "gather 4", "hm", "move 7 7", "move 1 1", "buy wooden_stick 1", "move 2 0", "craft wooden_staff 1"]
        web = self.web(way(replies)); self.start(web); whole = self.shape(web); lines = len(self.lines())
        real = play.Game.write
        class Break(BaseException): pass
        for torn in (False, True):
          for at in range(2, lines + 1):
            with self.subTest(at=at, torn=torn):
                self.game = self.at(f"g-{torn}-{at}"); web = self.web(way(replies)); count = [0]
                def write(self, line, **members):
                    count[0] += 1
                    if count[0] == at:
                        if torn:
                            self.file.write(b'{"line":"did","num'); self.file.flush()
                        else: real(self, line, **members)
                        raise Break
                    return real(self, line, **members)
                play.Game.write = write
                try:
                    with self.assertRaises(Break): self.start(web)
                finally: play.Game.write = real
                code, said = self.go(web)
                if at == lines and not torn: self.assertEqual(code, 1)
                else: self.assertEqual(code, 0, said)
                self.assertEqual(self.shape(web), whole)

    def test_each_step_is_on_the_disk_before_the_next(self):
        # Read from outside while the program runs: what a kill at this moment would leave.
        kinds = []
        def agent(n, text):
            held = self.lines(); kinds.append([one["line"] for one in held][-3:])
            self.assertEqual(held[-1]["text"], text)
            return WAY[n - 1] if n <= 6 else "bye"
        self.assertEqual(self.start(self.web(agent))[1]["accepted"], 6)
        self.assertEqual(kinds, [["game", "send"]] + [["turn", "did", "send"]] * 6)
        real, seen = play.Server.act, []
        def act(server, name, action):
            if len(self.lines("did")) < len(self.lines("turn")): seen.append(self.lines()[-1]["action"] == action)
            return real(server, name, action)
        play.Server.act = act; self.game = self.at("g2")
        try: self.start(self.web(way(WAY)))
        finally: play.Server.act = real
        self.assertEqual(seen, [True] * 6)

    def test_what_goes_wrong_on_the_line(self):
        odd = {("send", 1): dropped, ("send", 3): drop, ("send", 5): broken, ("send", 7): refuse("busy", 503),
               ("send", 9): refuse("later"), ("read", 2): drop, ("read", 4): broken, ("talk", 3): refuse("unavailable", 503)}
        web = self.web(way(WAY), lambda n, kind: odd.pop((kind, n), None))
        code, said = self.start(web)
        self.assertEqual((code, said["accepted"], len(web.sent), odd), (0, 6, 7, {}), said)

    def test_a_message_of_which_nothing_is_known_is_sent_anew_and_a_late_reply_is_not_played(self):
        web = self.web(way([{"state": "not_known"}, "move 1 0", {"state": "refused"}, "done"]))
        real = web.agent
        def agent(n, text):
            if n == 4: web.held[1] |= {"state": "answered", "turn": "t-1", "text": "move 0 1"}
            return real(n, text)
        web.agent = agent
        said = self.start(web)[1]
        self.assertEqual((said["accepted"], web.sent[0] == web.sent[1], web.sent[2] == web.sent[3]), (1, True, True))
        self.assertEqual([(l["number"], l["text"]) for l in self.lines("late")], [(1, "move 0 1")])
        web = self.web(lambda n, text: {"state": "not_known"}); self.game = self.at("g2")
        self.assertEqual((self.start(web)[0], len(web.sent)), (1, 3))

    def test_a_stop_after_the_last_message_sends_no_other(self):
        # Two messages were lost and have their replies since, so two lines are told of them.
        # The third game ends for want of room, with no last message at all.
        lost, real = {"state": "not_known"}, play.Game.write
        class Break(BaseException): pass
        for end in ("done", {"text": "move 1 0", "cut": "capacity"}):
            def met():
                web = self.web(way([lost, lost, end])); agent = web.agent
                def late(n, text):
                    if n == 3:
                        for one in (0, 1): web.held[one + 1] |= {"state": "answered", "turn": f"t-{one + 1}", "text": "hm"}
                    return agent(n, text)
                web.agent = late
                return web
            self.game = self.at(f"whole-{end == 'done'}"); web = met(); self.assertEqual(self.start(web)[0], 0)
            whole, sent = [one["line"] for one in self.lines()], len(web.sent)
            self.assertEqual((whole.count("late"), whole[-1]), (2, "end"))
            for at in range(whole.index("late"), len(whole)):
                with self.subTest(end=end, at=at):
                    self.game = self.at(f"g-{end == 'done'}-{at}"); web = met(); count = [0]
                    def write(self, line, **members):
                        count[0] += 1
                        if count[0] == at + 1: raise Break
                        return real(self, line, **members)
                    play.Game.write = write
                    try:
                        with self.assertRaises(Break): self.start(web)
                    finally: play.Game.write = real
                    self.assertEqual(self.go(web)[0], 0)
                    self.assertEqual(([one["line"] for one in self.lines()], len(web.sent)), (whole, sent))

    def test_what_a_person_has_to_mend_stops_it_and_go_goes_on(self):
        for word in ("not_loaded", "day_used", "owner_may_not", "another_run", "a_word_of_tomorrow"):
            with self.subTest(word):
                self.game = self.at(word); odd = {("send", 3): refuse(word)}
                web = self.web(way(WAY), lambda n, kind: odd.pop((kind, n), None))
                code, said = self.start(web)
                self.assertEqual(code, 1); self.assertIn(word, said["stopped"])
                self.assertEqual((self.go(web)[1]["accepted"], len(web.sent)), (6, 7))
        self.game = self.at("run"); web = self.web(way(WAY[:2] + [{"state": "gone"}]))
        self.assertIn("removed", self.start(web)[1]["stopped"])

    def test_a_turn_of_somebody_else_is_noted_and_numbers_stay_the_runs_own(self):
        web = self.web(way(["move 1 0", {"text": "gather 4", "others": 2}, "done"]))
        self.assertEqual(self.start(web)[1]["others"], 2)
        self.assertEqual([one["after"] for one in self.lines("send")], [0, 1, 4, 5])
        self.assertEqual(self.back("--through", 4)[1]["actions"], 2)
        self.assertEqual(self.back("--through", 2)[0], 1)


class SettingBack(Case):
    def test_another_game_is_told_at_its_first_difference(self):
        self.start(self.web(way(WAY)))
        whole = self.lines()
        def back(change, words, **k):
            lines = json.loads(json.dumps(whole)); change(lines)
            self.write("game.jsonl", "".join(json.dumps(one) + "\n" for one in lines))
            code, said = self.back(); self.assertEqual(code, 1); self.assertIn(words, said["stopped"])
        did = [i for i, one in enumerate(whole) if one["line"] == "did"]
        send = [i for i, one in enumerate(whole) if one["line"] == "send"]
        back(lambda l: l[did[1]].update(answer=l[did[1]]["answer"].replace('"xp":4', '"xp":5')), "action 2, 'gather 4'")
        back(lambda l: l[did[0]].update(action="move 0 1"), "answered otherwise at its action 1")
        back(lambda l: l[send[2]].update(text=l[send[2]]["text"] + " "), "would not be the same")
        back(lambda l: l[0]["character"].update(hp=1), "does not begin as it did")
        back(lambda l: l[0].update(digest="0"), "another build")
        back(lambda l: l.pop(did[2]), "would not be the same")

    def test_a_server_that_is_open_or_a_port_that_is_taken_is_refused(self):
        with self.assertRaisesRegex(play.Stop, "more than this machine"):
            port = free()
            with play.Server(STAND, sys.executable, port, ["main.py", str(port), "0.0.0.0"]): pass
        self.assertEqual(play.listens(port), set())
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0)); s.listen()
            with self.assertRaisesRegex(play.Stop, "is taken"):
                with play.Server(STAND, sys.executable, s.getsockname()[1]): pass
        with self.assertRaisesRegex(play.Stop, "did not start"):
            with play.Server(STAND, sys.executable, free(), ["-c", "raise SystemExit('no')"]): pass

    def test_the_servers_python_may_be_named_from_here(self):
        os.symlink(sys.executable, self.at("python"))
        with play.Server(STAND, os.path.relpath(self.at("python")), free()) as stands:
            self.assertEqual(stands.python, self.at("python"))

    def test_a_file_is_one_games_and_one_programs(self):
        web = self.web(way(["done"])); self.start(web)
        self.assertIn("there already", self.start(web)[1]["stopped"])
        held = play.Game(self.game)
        self.assertIn("another program", self.back()[1]["stopped"]); held.close()
        os.chmod(self.key, 0o644); self.game = self.at("g2")
        self.assertIn("chmod 600", self.start(web)[1]["stopped"]); self.assertFalse(os.path.exists(self.game))
        os.chmod(self.key, 0o600)
        with mock.patch.object(play.os, "link", side_effect=FileExistsError):
            self.assertIn("there already", self.start(web)[1]["stopped"])
        with self.assertRaisesRegex(play.Stop, "https alone"): play.Web("http://example.org", self.key)


class Outside(Case):
    def certificate(self, name, by=None, *more):
        key, made = self.at(name + ".key"), self.at(name + ".pem")
        extra = ["-CA", self.at(by + ".pem"), "-CAkey", self.at(by + ".key")] if by else []
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
                        "-days", "2", "-subj", f"/CN={name}", "-keyout", key, "-out", made, *extra, *more],
                       check=True, capture_output=True)
        return made, key

    def test_only_the_trusted_certificate_of_the_right_name_is_spoken_to(self):
        ca = ["-addext", "keyUsage=critical,keyCertSign"]
        self.certificate("ours", None, *ca); self.certificate("theirs", None, *ca)
        leaf = ["-addext", "basicConstraints=critical,CA:FALSE", "-addext"]
        for name, by, says, trusts, good in [("a", "ours", "IP:127.0.0.1", "ours", True), ("b", "ours", "DNS:elsewhere.example", "ours", False),
                                             ("c", "theirs", "IP:127.0.0.1", "ours", False), ("d", "ours", "IP:127.0.0.1", None, False)]:
            with self.subTest(name):
                web = self.web(way([])); made, key = self.certificate(name, by, *leaf, "subjectAltName=" + says)
                seen = web.server.RequestHandlerClass; asked = []
                class Told(seen):
                    def do_GET(self): asked.append(self.headers["Authorization"]); super().do_GET()
                web.server.RequestHandlerClass = Told
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); context.load_cert_chain(made, key)
                web.server.socket = context.wrap_socket(web.server.socket, server_side=True)
                web.server.handle_error = lambda *a: None
                ask = play.Web(web.url.replace("http:", "https:"), self.key, trusts and self.at(trusts + ".pem"))
                if good: self.assertEqual(ask.talk()["run"], "run-1"); self.assertEqual(len(asked), 1)
                else:
                    with self.assertRaisesRegex(play.Stop, "not one to trust"): ask.talk()
                    self.assertEqual(asked, [], "the key was given to a stranger")

    def test_the_certificate_that_weaver_webs_own_script_makes_is_taken(self):
        self.certificate("wwca", None, *sum((["-addext", x] for x in ("basicConstraints=critical,CA:TRUE,pathlen:0", "keyUsage=critical,keyCertSign,cRLSign",
            "extendedKeyUsage=serverAuth", "nameConstraints=critical,permitted;DNS:localhost,excluded;IP:0.0.0.0/0.0.0.0,excluded;IP:0:0:0:0:0:0:0:0/0:0:0:0:0:0:0:0")), []))
        made, key = self.certificate("ww", "wwca", *sum((["-addext", x] for x in ("basicConstraints=critical,CA:FALSE", "keyUsage=critical,digitalSignature",
            "extendedKeyUsage=serverAuth", "subjectAltName=DNS:localhost")), []))
        web = self.web(way([])); context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); context.load_cert_chain(made, key)
        web.server.socket = context.wrap_socket(web.server.socket, server_side=True); web.server.handle_error = lambda *a: None
        at = web.url.replace("http://127.0.0.1", "https://localhost")
        self.assertEqual(play.Web(at, self.key, self.at("wwca.pem")).talk()["run"], "run-1")
        with self.assertRaisesRegex(play.Stop, "not one to trust"): play.Web(at.replace("localhost", "127.0.0.1"), self.key, self.at("wwca.pem")).talk()

    def test_the_games_code_is_only_read_and_may_be_somebody_elses(self):
        code = self.at("code"); shutil.copytree(STAND, code)
        for args in (["init", "-q"], ["add", "."], ["-c", "user.name=a", "-c", "user.email=a@example.org", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", code, *args], check=True, capture_output=True)
        for at, below, names in os.walk(code):
            for name in names: os.chmod(os.path.join(at, name), 0o444)
        for at, below, names in os.walk(code): os.chmod(at, 0o555)
        def shape(): return sorted((os.path.join(a, n), os.stat(os.path.join(a, n)).st_mtime_ns) for a, b, c in os.walk(code) for n in b + c)
        before = shape(); os.environ["GIT_TEST_ASSUME_DIFFERENT_OWNER"] = "1"
        try:
            web = self.web(way(["move 1 0", "done"])); real = self.of
            self.of = lambda web: [code if a == STAND else a for a in real(web)]
            self.assertEqual(self.start(web)[0], 0)
        finally:
            del os.environ["GIT_TEST_ASSUME_DIFFERENT_OWNER"]
            for at, below, names in os.walk(code): os.chmod(at, 0o755)
        self.assertRegex(self.lines("game")[0]["commit"], "^[0-9a-f]{40}$")
        self.assertEqual(shape(), before)


class PlayingOn(Case):
    def first(self):
        self.start(self.web(way(WAY[:2] + ["move 5 5", "done"])))
        said = [one["text"] for one in self.lines("send") if one["after"] == 2][0]
        return self.write("changed", said.replace("\n" + play.HOW[0], "\nBuy a wooden_stick next.\n" + play.HOW[0]) + "\n")
    def second(self, reply="move 1 1", by="played_on", run="run-2", turn=3, replies=WAY[3:]):
        web = self.web(way(replies), run=run, turn=turn)
        web.last = {"turn": f"t-{turn}", "by": {"kind": by}, "state": "answered", "text": reply, "cut": None}
        return web
    def on(self, web, changed, through=2):
        return self.ask("on", self.game, self.at("two"), "--through", through, "--changed", changed, *self.of(web))

    def test_a_second_game_goes_on_from_the_turn(self):
        changed = self.first(); web = self.second()
        before = read(self.game)
        self.assertEqual(self.ask("fair", self.game, "--through", 2, "--changed", changed), (0, {"fair": True, "why": None}))
        code, said = self.on(web, changed)
        self.assertEqual((code, said["why"], said["accepted"]), (0, "reached", 6), said)
        self.assertEqual(read(self.game), before, "the first game is never changed")
        self.assertIn("You did: move 1 1. It worked.", web.sent[0])
        two = self.at("two"); self.assertEqual(self.lines("game", two)[0]["from"]["run"], "run-1")
        self.assertEqual([one["after"] for one in self.lines("send", two)], [3, 4, 5, 6])
        self.game = two; self.assertEqual(self.back()[1]["actions"], 6)
        self.assertEqual(self.back("--through", 4)[1]["actions"], 4)

    def test_no_second_game_where_it_would_not_be_one(self):
        changed = self.first()
        lie = self.write("lie", read(changed).replace("ash_wood 4", "ash_wood 9"))
        self.assertFalse(self.ask("fair", self.game, "--through", 2, "--changed", lie)[1]["fair"])
        for web, text, words in [(self.second(), lie, "not fair"), (self.second(run="run-1"), changed, "not in a second run"),
                                 (self.second(by="person"), changed, "not the one played on"),
                                 (self.second(turn=4), changed, "not the one played on")]:
            code, said = self.on(web, text)
            self.assertEqual(code, 1); self.assertIn(words, said["stopped"]); self.assertEqual(web.sent, [])
            self.assertFalse(os.path.exists(self.at("two")))

    def test_a_first_reply_that_is_not_there_is_no_reply_of_the_agent(self):
        changed = self.first(); web = self.second(); web.last |= {"state": "gone", "text": None}
        code, said = self.on(web, changed)
        self.assertEqual((code, web.sent), (1, [])); self.assertIn("is not there to read", said["stopped"])
        # Nothing was written, so the same call goes on once the record has come.
        self.assertFalse(os.path.exists(self.at("two")))
        web.last |= {"state": "answered", "text": "move 1 1"}
        self.assertEqual(self.on(web, changed)[1]["accepted"], 6)

    def test_a_first_reply_that_holds_no_action_is_told(self):
        web = self.second(reply="Let me think.", replies=["done"])
        self.assertEqual(self.on(web, self.first())[1]["accepted"], 2)
        self.assertIn("no action after the word Action:", web.sent[0])


if __name__ == "__main__":
    unittest.main()
