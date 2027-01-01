#!/usr/bin/env python3
"""Plays one game of HeroBench with an agent that Weaver Web talks to.

    play.py start GAME.jsonl --task TASK.json --name NAME [the options below]
    play.py go    GAME.jsonl [the options below]
    play.py back  GAME.jsonl [--through N] --server DIR --python FILE [--port 8001]
    play.py fair  GAME.jsonl --through N --changed TEXT
    play.py on    GAME.jsonl NEW.jsonl --through N --changed TEXT [the options below]

      --web URL --key FILE [--ca FILE]     Weaver Web, and this program's key there
      --server DIR --python FILE           the game's server, and the python that runs it
      [--port 8000] [--most 200]           its port, and the most messages of one game

start   begins a game and plays it to its end.
go      goes on with one that was broken off.
back    sets a game back on a second server, up to turn N, and says if it is the same.
fair    says if a changed message leaves the game's facts as they are.
on      goes on in a second run, which a person has played on from turn N.

GAME.jsonl holds all of one game, a line for each step, and each is written before the
step that follows from it. It holds the talk, so it is as private as the talk is.

A hard kill leaves a folder `play-server-...` in the temporary folder. It holds nothing that
the game's file does not, and may be removed.

**No move is made twice, and none is lost.** The server lives as long as this program and
holds nothing that the file does not. So after any break the game is set back from the
file on a new server, each answer held against the recorded one, and then goes on.

Exit 0 when it did what was asked, 1 when it could not or the answer is no, 2 for a wrong
command. Standard library alone.
"""
import argparse
import unicodedata
import ctypes
import fcntl
import hashlib
import http.client
import json
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.parse

HERE = "127.0.0.1"
SKILLS = ("mining", "woodcutting", "fishing", "weaponcrafting", "gearcrafting",
          "jewelrycrafting", "cooking")
SLOTS = ("weapon", "shield", "helmet", "body_armor", "leg_armor", "boots", "ring1", "ring2",
         "amulet", "artifact1", "artifact2", "artifact3", "consumable1", "consumable2")
ELEMENTS = ("fire", "earth", "water", "air")
TEXT_MOST = 48000
AT_ONCE = 500  # the game gathers and crafts one by one, and one answer may not take minutes


class Stop(Exception):
    """Nothing more can be done now. The file is whole, and `go` goes on from it."""


# ---------------------------------------------------------------- how a reply is read

NUMBER, COUNT, CODE = r"(?:0|-?[1-9][0-9]{0,5})", r"[1-9][0-9]{0,5}", r"[a-z][a-z0-9_]*"
SLOT = "(?:" + "|".join(SLOTS) + ")"
ACTION = re.compile(rf"move {NUMBER} {NUMBER}|gather {COUNT}|(?:craft|buy) {CODE} {COUNT}"
                    rf"|equip {SLOT} {CODE}(?: 1)?|unequip {SLOT}(?: 1)?|fight|done")
AROUND = " \t\r`*\"'.\u201c\u201d\u2018\u2019"


MARK = re.compile(r"\baction ?:", re.IGNORECASE)


def read(reply):
    """The action of a reply, or None, and how many it held. **One action stands there to be
    taken: after the word `Action:` up to the end of its line, or as a whole line.** One in a
    sentence is never picked out, and two are none. A mark with no action after it counts as
    one too, so nothing is taken beside it."""
    found = []
    for line in reply.splitlines():
        before, *marked = MARK.split(line)
        bare = [" ".join(one.strip(AROUND).lower().split()) for one in (before, *marked)]
        found += [one if ACTION.fullmatch(one) else None for one in bare[1:]]
        found += [bare[0]] if ACTION.fullmatch(bare[0]) else []
    # One thing goes into a slot, so a 1 after it says nothing new.
    found = [one and (one.removesuffix(" 1") if "equip " in one else one) for one in found]
    return (found[0] if len(found) == 1 else None), len([one for one in found if one])


def too_many(action):
    word, *more = action.split()
    return word in ("gather", "craft", "buy") and int(more[-1]) > AT_ONCE


# ---------------------------------------------------------------- the game's server

def digest_of(directory):
    """What the server is built of. Two servers of one digest answer alike."""
    whole = hashlib.sha256()
    files = [os.path.join(directory, "main.py")]
    for at, below, names in os.walk(os.path.join(directory, "app")):
        below[:] = sorted(name for name in below if name not in ("__pycache__", "tests"))
        files += [os.path.join(at, name) for name in names if name.endswith((".py", ".json"))]
    for path in sorted(files):
        with open(path, "rb") as file:
            one = hashlib.sha256(file.read()).hexdigest()
        whole.update(f"{one}  {os.path.relpath(path, directory)}\n".encode())
    return whole.hexdigest()


def commit_of(directory):
    # The code may belong to another account than the game's, which git else refuses to read.
    said = subprocess.run(["git", "-c", "safe.directory=*", "-C", directory, "rev-parse", "HEAD"],
                          capture_output=True,
                          text=True)
    return said.stdout.strip() if said.returncode == 0 else None


def listens(port):
    """The addresses that this machine listens on at `port`, as the kernel spells them."""
    held = set()
    for path in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(path) as file:
                rows = [line.split() for line in file.readlines()[1:]]
        except OSError:
            continue
        for row in rows:
            address, _, at = row[1].partition(":")
            if row[3] == "0A" and int(at, 16) == port:
                held.add(address)
    return held


def _die_with_parent():
    ctypes.CDLL(None).prctl(1, signal.SIGKILL)


class Server:
    """**The game's server, on this machine's own address and nowhere else.** It asks for no
    password, so whoever reached it could change the game."""

    def __init__(self, directory, python, port, command=None):
        self.directory, self.port = os.path.abspath(directory), port
        # It is started in another folder. The link itself stays, since a virtual environment is
        # known by it.
        self.python = os.path.abspath(python) if os.sep in python else python
        self.command = command or ["-m", "uvicorn", "main:app", "--host", HERE,
                                   "--port", str(port), "--log-level", "warning"]
        self.running = self.home = None

    def __enter__(self):
        if listens(self.port):
            raise Stop(f"port {self.port} is taken on this machine, so no server was started")
        # Its database and its data are named from where it stands.
        self.home = tempfile.mkdtemp(prefix="play-server-")
        for name in ("main.py", "app"):
            os.symlink(os.path.join(self.directory, name), os.path.join(self.home, name))
        self.log = open(os.path.join(self.home, "log"), "wb")
        surroundings = {"PATH": "/usr/bin:/bin", "HOME": self.home, "PYTHONDONTWRITEBYTECODE": "1"}
        try:
            self.running = subprocess.Popen(
                [self.python, *self.command], cwd=self.home, env=surroundings,
                stdin=subprocess.DEVNULL, stdout=self.log, stderr=subprocess.STDOUT,
                preexec_fn=_die_with_parent)
            self._stands()
        except BaseException:
            self.__exit__()
            raise
        return self

    def _stands(self):
        end = time.monotonic() + 60
        while time.monotonic() < end:
            if self.running.poll() is not None:
                raise Stop("the game's server did not start: " + self._said())
            where = listens(self.port)
            if where and where != {"0100007F"}:
                raise Stop("the game's server listens on more than this machine's own address")
            if where:
                try:
                    if self.ask("GET", "/maps/0/0")[0] == 200:
                        return
                except Stop:
                    pass
            time.sleep(0.05)
        raise Stop("the game's server did not answer within a minute: " + self._said())

    def _said(self):
        self.log.flush()
        with open(self.log.name, "rb") as file:
            return ascii(file.read()[-600:].decode("utf-8", "replace"))

    def __exit__(self, *_):
        if self.running and self.running.poll() is None:
            self.running.terminate()
            try:
                self.running.wait(10)
            except subprocess.TimeoutExpired:
                self.running.kill()
                self.running.wait()
        self.log.close()
        shutil.rmtree(self.home, ignore_errors=True)

    def ask(self, method, path, body=None):
        """(status, the answer's text). A lost answer stops the game, which `go` sets back."""
        link = http.client.HTTPConnection(HERE, self.port, timeout=60)
        try:
            sent = None if body is None else json.dumps(body)
            link.request(method, path, sent, {"Content-Type": "application/json"})
            answer = link.getresponse()
            return answer.status, answer.read().decode("utf-8")
        except (OSError, http.client.HTTPException, UnicodeDecodeError) as error:
            raise Stop(f"the game's server gave no answer to {path}: {error!r}")
        finally:
            link.close()

    def good(self, method, path, body=None):
        status, text = self.ask(method, path, body)
        if status != 200:
            raise Stop(f"the game's server said {status} to {path}: {text[:300]}")
        return json.loads(text)

    def make(self, name, start):
        told = {key: value for key, value in start.items() if key not in ("name", "skin")}
        self.good("POST", "/characters/create_custom",
                  {"name": name, "skin": start.get("skin") or "men1", "char_data": told})
        return self.good("GET", f"/characters/{name}")

    def character(self, name):
        return self.good("GET", f"/characters/{name}")

    def tile(self, x, y):
        return self.good("GET", f"/maps/{x}/{y}")

    def act(self, name, action):
        word, *more = action.split()
        body = {
            "move": lambda: {"x": int(more[0]), "y": int(more[1])},
            "fight": lambda: None,
            "gather": lambda: int(more[0]),
            "craft": lambda: {"code": more[0], "quantity": int(more[1])},
            "buy": lambda: {"code": more[0], "quantity": int(more[1])},
            "equip": lambda: {"slot": more[0], "code": more[1], "quantity": 1},
            "unequip": lambda: {"slot": more[0], "quantity": 1},
        }[word]()
        road = {"gather": "gathering", "craft": "crafting"}.get(word, word)
        return self.ask("POST", f"/my/{name}/action/{road}", body)


def told(answer):
    try:
        held = json.loads(answer)
    except ValueError:
        held = None
    return held if isinstance(held, dict) else {"error": {"message": "the game itself failed."}}


def accepted(status, answer):
    """The character after an action that the game took, or None where it refused."""
    if status != 200:
        return None
    held = told(answer)
    if not isinstance(held, dict) or not isinstance(held.get("character"), dict):
        raise Stop("the game's server took an action and gave no character back")
    return held["character"]


# ---------------------------------------------------------------- what the agent is told

def nice(numbers):
    return ", ".join(f"{name} {value}" for name, value in numbers if value) or "none"


def why_not(answer):
    why = (answer.get("error") or {}).get("message", answer)
    if isinstance(why, dict) and "missing_items" in why:
        level, held = why["skill_level"], why["errors"]
        said = [] if held["on_workshop_tile"] else ["you are not at its workshop"]
        said += [] if held["needed_skill_level"] else [
            f"it needs {level['skill']} level {level['needed']} and yours is {level['current']}"]
        said += [] if held["enough_items_for_craft"] else ["you hold too little for it"]
        return ", and ".join(said) + "."
    why = why if isinstance(why, str) else json.dumps(why)
    return " ".join(why.split())[:300]


def last_line(last):
    """What came of the last message. Every other line is a fact of the game."""
    kind = last["kind"]
    if kind == "new":
        return "A new game. Nothing is done yet."
    if kind == "did":
        if last["accepted"]:
            fight = last["answer"].get("fight")
            if fight and fight.get("result") != "win":
                return f"You did: {last['action']}. You lost the fight and stand at the start again."
            return f"You did: {last['action']}. It worked."
        return f"You did: {last['action']}. The game refused it: {why_not(last['answer'])}"
    if kind == "unread":
        held = {0: "no action after the word Action:",
                1: "the word Action: with no action after it on its line"}.get(last["held"], f"{last['held']} actions")
        return f"Your last reply held {held}, so nothing was done."
    return {"cut": "Your last reply was cut off, so nothing was done.",
            "stopped": "Your last turn ended without its reply, so nothing was done.",
            "no_reply": "You gave no reply, so nothing was done.",
            "too_many": f"You asked for more than {AT_ONCE} at once, so nothing was done."}[kind]


def facts(task, character, tile):
    """**The game as it stands, from the task and the server alone**: the same game gives the
    same lines, so one that was set back can be held against its first self."""
    info = task["task_info"]
    content = tile.get("content") or {}
    here = content.get("code")
    place = {"workshop": f"the {here} workshop", "grand_exchange": "the Grand Exchange"}
    stands = f"On this tile: {place.get(content.get('type'), here)}." if here else \
        "Nothing is on this tile."
    bag = ", ".join(f"{one['code']} {one['quantity']}" for one in character["inventory"])
    lines = [f"You are at {character['x']},{character['y']}. {stands} "
             f"Health {character['hp']}. You hold: {bag or 'nothing'}."]
    worn = [(slot, character[f"{slot}_slot"]) for slot in SLOTS]
    monsters = info.get("Monsters") or []
    if monsters or any(code for _, code in worn):
        free = ", ".join(slot for slot, code in worn if not code)
        lines.append("You wear: " + (", ".join(f"{s} {c}" for s, c in worn if c) or "nothing")
                     + (f". Empty: {free}." if free else "."))
    if monsters:
        of = lambda what: nice((e, character[f"{what}_{e}"]) for e in ELEMENTS)
        lines.append(f"You attack with {of('attack')}. Your damage bonus in percent: {of('dmg')}. "
                     f"You resist in percent: {of('res')}.")

    boss = task.get("monster_name")
    target = goal(task)
    lines.append(f"Your task: win a fight against 1 {target}." if boss else
                 f"Your task: craft 1 {target}.")
    for one in monsters:
        of = lambda what: nice((e, one[f"{what}_{e}"]) for e in ELEMENTS)
        lines.append(f"{one['code']}: health {one['hp']}, attacks with {of('attack')}, resists in "
                     f"percent {of('res')}. If you win, it gives "
                     + (", ".join(f"1 {drop['code']}" for drop in one["drops"]) or "nothing") + ".")
    skills = {}
    known = {item["code"]: item for part in ("Craftable items", "Resources", "Items stats")
             for item in info.get(part) or []}
    for item in known.values():
        said, craft = [], item.get("craft")
        if craft:
            skills[craft["skill"]] = character[f"{craft['skill']}_level"]
            needs = " and ".join(f"{part['quantity']} {part['code']}" for part in craft["items"])
            said.append(f"1 {item['code']} needs {needs}, made at the {craft['skill']} workshop, "
                        f"level {craft['level']}")
        elif item.get("subtype") == "grand_exchange":
            said.append(f"{item['code']} is bought at the Grand Exchange")
        elif item.get("subtype") in SKILLS:
            skills[item["subtype"]] = character[f"{item['subtype']}_level"]
            said.append(f"{item['code']} is gathered, {item['subtype']} level {item['level']}")
        if item.get("effects") and monsters:
            said.append(f"{item['code']} is a {item['type']} from level {item['level']} on, with "
                        + ", ".join(f"{e['name']} {e['value']}" for e in item["effects"]))
        lines += [one + "." for one in said]
    levels = [f"{skill} {level}" for skill, level in sorted(skills.items())]
    levels += [f"fighting {character['level']}"] if monsters else []
    if levels:
        lines.append("Your levels: " + ", ".join(levels) + ".")

    places = []
    for one in info.get("Locations") or []:
        held = one.get("content") or {}
        named = {"workshop": f"{held.get('code')} workshop",
                 "grand_exchange": "Grand Exchange"}.get(held.get("type"), held.get("code"))
        places.append(f"{named} at {one['x']},{one['y']}")
    lines.append("Places: " + ". ".join(places) + ".")
    return lines


HOW = [
    "Reply in exactly two lines. Line 1: your reason, in one sentence. Line 2: the word Action: and "
    "then your action, and nothing after it.",
    "A whole reply looks like this:",
    "The helmet is of no use here, so I take it off.",
    "Action: unequip helmet",
    "The actions, of which you take one:",
    "move X Y (you go to the tile X,Y. X and Y are the place itself and not the way there. It must "
    "be next to your tile: its x differs from yours by at most 1, and its y too)",
    "gather N (N times, what is on your tile)",
    "craft CODE N",
    "buy CODE N",
    "equip SLOT CODE",
    "unequip SLOT",
    "fight (the monster on your tile)",
    "done (only when the task is done)"]
FIXED = HOW[:2] + HOW[4:]  # all but the example, whose words may be changed


def goal(task):
    if task.get("monster_name"):
        named = task["monster_name"].lower()
        for one in task["task_info"].get("Monsters") or []:
            if named in (one["name"].lower(), one["code"].lower()):
                return one["code"]
        raise Stop(f"the task names the monster {named!r} and does not describe it")
    return task["crafting_tree"]["code"]


def reached(task, action, answer):
    """Whether this accepted action did what the task asks."""
    target = goal(task)
    if task.get("monster_name"):
        return action == "fight" and answer["fight"]["result"] == "win" and \
            answer.get("on") == target
    return action.startswith(f"craft {target} ")


STATE = re.compile(r"you are at\b|health \d|you hold|on (?:this|your) tile|you wear|you attack with"
                   r"|you resist|your damage|your levels?\b|your task\b|places:|you did:"
                   r"|you have (?:\d|no\b)", re.IGNORECASE)
# The other lines that `facts` and `last_line` write, and the end of a game, each by the words
# that no advice needs. The forms stand in WeaverAnalysis, `weaver-analysis-Spec` section 18. A
# test holds this to every line that they write, so one with new words has to come in here too.
FACT = re.compile(
    r"\b[a-z]\w* is bought at the grand exchange\b"
    r"|\b[a-z]\w* is gathered, [a-z]\w* level -?\d"
    r"|\b\d+ [a-z]\w* needs? \d+ [a-z]|\bmade at the [a-z]\w* workshop, level\b"
    r"|\b[a-z]\w* is an? [a-z]\w* from level -?\d"
    r"|: health -?\d|\battacks with (?:none\b|[a-z]\w* -?\d)|\bresists in percent\b"
    r"|\bif you win, it gives\b|\bempty: [a-z]"
    r"|\ba new game\. nothing is done\b|\bso nothing was done\b|\byour last reply (?:held|was)\b"
    r"|\byour last turn ended\b|\byou gave no reply\b|\byou asked for more than \d"
    r"|\byou lost the fight\b|\bthe game refused it\b"
    r"|(?:^|[-.!?:] )the task is (?:not )?done\b|\bthe game is over\b", re.IGNORECASE)


def bought_beside(task, did):
    """What was bought though the task does not mark it as bought, and what it served for. The
    exchange sells every item, so a game may be shortened by it. That is allowed and is said.
    It tells what was done and no intent: `goal`, `part_of` a recipe of the task, `worn`."""
    info = task["task_info"]
    marked = {item["code"] for part in ("Resources", "Items stats", "Craftable items")
              for item in info.get(part) or [] if item.get("subtype") == "grand_exchange"}
    target = None if task.get("monster_name") else goal(task)
    found = {}
    for one in did:
        word, *more = one["action"].split()
        if one["status"] != 200:
            continue
        if word == "buy" and more[0] not in marked:
            held = found.setdefault(more[0], {
                "code": more[0], "quantity": 0, "goal": more[0] == target,
                "part_of": sorted(item["code"] for item in info.get("Craftable items") or []
                                  if any(part["code"] == more[0]
                                         for part in (item.get("craft") or {}).get("items", []))),
                "worn": []})
            held["quantity"] += int(more[1])
        elif word == "equip" and more[1] in found and more[0] not in found[more[1]]["worn"]:
            found[more[1]]["worn"].append(more[0])
    return list(found.values())


def tells(text):
    """Whether these words have the form of a fact, however they are spaced or set off."""
    plain = "".join(one for one in unicodedata.normalize("NFKC", text)
                    if one not in "*`" and unicodedata.category(one) != "Cf")
    plain = " ".join(plain.split())
    return STATE.search(plain) or FACT.search(plain)


def unfair(recorded, changed):
    """Why a changed message may not be played on with, or None. **What the agent is told to do
    may change, and never what the game is**: every fact stands as it stood, in its order, and
    a line beside them has the form of none, nor of what came of the last action, also where it
    is broken in two. It cannot know a lie in other words, so whoever changes a message still
    reads it."""
    held = recorded.split("\n")
    wanted, how = held[:held.index(HOW[0])], FIXED
    at, beside = 0, []
    for line in changed.split("\n"):
        if at < len(wanted) and line == wanted[at]:
            at, beside = at + 1, []
        elif line in how:
            beside = []
        else:
            beside.append(line)
            if tells(line) or tells(" ".join(beside)):
                return f"this line speaks of the game's state itself: {line}"
    if at < len(wanted):
        return f"this fact is not in it as it was, or not in its place: {wanted[at]}"
    if any(line not in changed.split("\n") for line in how):
        return "it does not say any more what an action is"
    return None


# ---------------------------------------------------------------- the file of one game

class Game:
    def __init__(self, path, fresh=False):
        """A fresh game stands beside its path until `place`, so a file that has the name
        holds a whole beginning."""
        self.path, self.at = path, path + ".begun" if fresh else path
        if fresh and os.path.lexists(path):
            raise Stop(f"{path} is there already, and one file holds one game")
        try:
            self.file = open(self.at, "w+b" if fresh else "r+b")
        except OSError as error:
            raise Stop(f"{path}: {error}")
        try:
            self.read(fresh)
        except BaseException:
            self.close()
            raise

    def read(self, fresh):
        path = self.path
        os.chmod(self.at, 0o600)
        try:
            fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Stop(f"another program plays the game of {path} now")
        whole = self.file.read()
        kept = whole[:whole.rfind(b"\n") + 1]
        # A break while a line was written leaves a part of it, and the step after it was not
        # taken.
        if kept != whole:
            self.file.truncate(len(kept))
        self.file.seek(0, os.SEEK_END)
        try:
            self.lines = [json.loads(line) for line in kept.splitlines()]
        except ValueError:
            raise Stop(f"{path} holds a line that is not JSON")
        if not fresh and (not self.lines or self.lines[0].get("line") != "game"):
            raise Stop(f"{path} does not hold a game")

    def write(self, line, **members):
        one = {"line": line, **members}
        self.file.write((json.dumps(one) + "\n").encode())
        self.file.flush()
        os.fsync(self.file.fileno())
        self.lines.append(one)
        return one

    def place(self):
        try:
            os.link(self.at, self.path)
        except FileExistsError:
            raise Stop(f"{self.path} is there already, and one file holds one game")
        os.unlink(self.at)
        return self

    @property
    def head(self):
        return self.lines[0]

    def of(self, kind):
        return [one for one in self.lines if one["line"] == kind]

    def close(self):
        self.file.close()


def turn_of(line):
    held = re.fullmatch(r"t-([0-9]+)", line.get("turn") or "")
    return int(held[1]) if held else None


def stands_after(game):
    """The number of the last turn that this game knows of, by the run's own count. A turn of
    somebody else is counted there too."""
    known = [turn_of(one) for one in game.of("turn")]
    return next((at for at in reversed(known) if at), game.head.get("through") or 0)


def message_after(lines, through):
    """Where the message after turn `through` stands in the file."""
    for at, one in enumerate(lines):
        if one["line"] == "send" and one["after"] == through and not one.get("closing"):
            return at
    raise Stop(f"the game sent no message after turn {through}")


class Board:
    """The game as it stands: the character, its tile and what came of the last message."""

    def __init__(self, server, head):
        self.server, self.head, self.task = server, head, head["task"]
        self.last = {"kind": "new"}
        self.over = False
        self.character = server.make(head["name"], head["start"])
        self._look()

    def _look(self):
        self.tile = self.server.tile(self.character["x"], self.character["y"])

    def message(self):
        return "\n".join([last_line(self.last), *facts(self.task, self.character, self.tile), *HOW])

    def give(self, action):
        """Gives one action to the server and tells (status, answer)."""
        on = (self.tile.get("content") or {}).get("code")
        status, answer = self.server.act(self.head["name"], action)
        after = accepted(status, answer)
        held = told(answer)
        if after is not None:
            self.over = self.over or reached(self.task, action, {**held, "on": on})
            self.character = after
            self._look()
        self.last = {"kind": "did", "action": action, "accepted": after is not None, "answer": held}
        return status, answer


def set_back(server, lines, through=None):
    """**The recorded game on a new server**, up to turn `through` or whole. Each accepted
    action is given again and its answer held against the recorded one, byte for byte, and so
    is each message. At the first difference it stops: the board is then another one."""
    head = lines[0]
    board = Board(server, head)
    if board.character != head["character"]:
        raise Stop("the character does not begin as it did, so this is another game")
    given = 0
    for one in lines[1:None if through is None else message_after(lines, through)]:
        if one["line"] == "send" and not one.get("closing") and board.message() != one["text"]:
            raise Stop(f"message {one['number']} would not be the same, after {given} actions")
        elif one["line"] == "turn" and one["last"]:
            board.last = one["last"]
        elif one["line"] == "did":
            if one["status"] != 200:
                # A refused action changed nothing, so it is not given again.
                board.last = {"kind": "did", "action": one["action"], "accepted": False,
                              "answer": told(one["answer"])}
                continue
            status, answer = board.give(one["action"])
            if (status, answer) != (one["status"], one["answer"]):
                raise Stop(f"the game answered otherwise at its action {given + 1}, "
                           f"{one['action']!r}, so it is another game from there")
            given += 1
    if board.server.character(head["name"]) != board.character:
        raise Stop("the character is not as its last answer left it")
    return board, given


# ---------------------------------------------------------------- Weaver Web

class Web:
    """The three asks of a program that talks. The key goes in the header, to this one
    address, and is written nowhere."""

    TRIES, PAUSE, LATER = 30, 2, 900

    def __init__(self, url, key, ca=None):
        self.at = urllib.parse.urlsplit(url)
        if self.at.scheme != "https" and self.at.hostname != HERE:
            raise Stop("Weaver Web is asked over https alone")
        if self.at.path not in ("", "/") or self.at.query:
            raise Stop("--web is Weaver Web's address, with nothing after it")
        if os.stat(key).st_mode & 0o077:
            raise Stop(f"{key} may be read by others: chmod 600")
        with open(key) as file:
            self.key = file.read().strip()
        self.trust = ssl.create_default_context(cafile=ca) if self.at.scheme == "https" else None

    def once(self, method, path, body=None):
        if self.trust:
            link = http.client.HTTPSConnection(self.at.hostname, self.at.port, timeout=60,
                                               context=self.trust)
        else:
            link = http.client.HTTPConnection(self.at.hostname, self.at.port, timeout=60)
        head = {"Authorization": f"Bearer {self.key}"}
        if body is not None:
            head["Content-Type"] = "application/json"
        try:
            link.request(method, "/programs/v1/" + path, body and json.dumps(body), head)
            answer = link.getresponse()
            held = json.loads(answer.read())
        except ssl.SSLCertVerificationError as error:
            raise Stop(f"Weaver Web's certificate is not one to trust: {error.verify_message}")
        except (OSError, http.client.HTTPException, ValueError):
            return None
        finally:
            link.close()
        good = isinstance(held, dict) and (answer.status in (200, 202) or "refused" in held)
        return held if good else None

    def ask(self, method, path, body=None):
        """The very same ask until it has an answer, which the contract calls safe."""
        tries = later = 0
        while tries < self.TRIES and later < self.LATER:
            held = self.once(method, path, body)
            word = (held or {}).get("refused")
            if held is not None and word not in ("busy", "unavailable", "later"):
                return held
            # Recorded turns that are played to the agent may take long.
            later, tries = later + (word == "later"), tries + (word != "later")
            time.sleep(self.PAUSE)
        raise Stop("Weaver Web gives no answer now. `go` goes on when it does")

    def talk(self):
        return refused(self.ask("GET", "talk"))

    def end_of(self, number):
        while True:
            held = refused(self.ask("GET", f"messages/{number}?wait=30"))
            if held["state"] != "waiting":
                return held

    def send(self, number, run, text):
        """Sends one message and waits for its end. The same number twice sends it once."""
        while True:
            held = self.ask("POST", "messages", {"number": number, "run": run, "text": text})
            if held.get("refused") != "one_under_way":
                break
            self.end_of(held["number"])
        refused(held)
        return self.end_of(number) if held["state"] == "waiting" else held


def refused(held):
    if "refused" in held:
        raise Stop(f"Weaver Web refused it, {held['refused']}: {held.get('say', '')}")
    return held


# ---------------------------------------------------------------- playing

NO_END = 3  # messages in a row of which nothing became known


def judged(end):
    """What an end of a message means for the game: (action or None, what came of it)."""
    if end["state"] == "no_reply":
        return None, {"kind": "no_reply"}
    if end["state"] == "stopped":
        return None, {"kind": "stopped"}
    if end.get("cut"):
        return None, {"kind": "cut"}
    action, held = read(end["text"] or "")
    if action and too_many(action):
        return None, {"kind": "too_many"}
    return action, None if action else {"kind": "unread", "held": held}


def take(game, end, number):
    """Writes down what a message came to, before anything is done of it."""
    action, last = judged(end)
    # Turns between that are not this game's: of somebody else, or of a lost message.
    turn, since = turn_of(end), stands_after(game)
    others = turn - since - 1 if turn and turn > since + 1 else 0
    return game.write("turn", number=number, turn=end.get("turn"), state=end["state"],
                      text=end.get("text"), cut=end.get("cut"), action=action, last=last,
                      others=others)


def play(game, web, server, most):
    """Goes on from wherever the file ends, to the end of the game."""
    if game.of("end"):
        raise Stop("this game has its end already")
    board, _ = set_back(server, game.lines)
    run = game.head["run"]
    lost = 0
    while True:
        last = game.lines[-1]
        if last["line"] == "turn" and last["action"] and last["action"] != "done":
            # Written down and not yet told as done: the new server has not seen it.
            status, answer = board.give(last["action"])
            game.write("did", number=last["number"], action=last["action"], status=status,
                       answer=answer)
            continue
        # The last message had its end. Lines of late replies may stand after it, where the
        # program stopped among them.
        closed = game.of("closed")
        if closed:
            return over(game, web, board, closed[-1]["why"])
        turned = game.of("turn")
        why = None
        if board.over:
            why = "reached"
        elif turned and turned[-1]["action"] == "done":
            why = "said_done"
        elif turned and turned[-1]["cut"] == "capacity":
            why = "capacity"
        elif len(game.of("send")) >= most:
            why = "most_messages"
        if last["line"] == "send":
            number, text, closing = last["number"], last["text"], last.get("closing")
        else:
            if why:
                if why == "capacity":  # a last message would find no room
                    return over(game, web, board, why)
                closing = why
                text = last_line(board.last)
                text += " The task is done." if board.over else " The task is not done."
                text += " The game is over, and no action is needed."
            else:
                closing, text = False, board.message()
            if len(json.dumps(text).encode()) > TEXT_MOST:
                raise Stop("the message is longer than Weaver Web takes")
            sent = [one["number"] for one in game.of("send")]
            number = max([web.talk()["last_number"], *sent]) + 1
            game.write("send", number=number, text=text,
                       after=stands_after(game),
                       **({"closing": why} if closing else {}))
        end = web.send(number, run, text)
        if closing:
            game.write("closed", why=closing, number=number, state=end["state"], text=end.get("text"))
            return over(game, web, board, closing)
        if end["state"] in ("not_known", "refused"):
            # No reply was read, so nothing was done. The same state goes under a new number.
            game.write("lost", number=number, state=end["state"])
            lost += 1
            if lost >= NO_END:
                raise Stop(f"{lost} messages in a row came to nothing that is known")
            continue
        if end["state"] == "gone":
            raise Stop("the record that held the reply was removed")
        lost = 0
        if take(game, end, number)["last"]:
            board.last = game.lines[-1]["last"]


def over(game, web, board, why):
    # A message that was lost may have got its reply since. It is told, once, and never acted on.
    told = [one["number"] for one in game.of("late")]
    for one in game.of("lost"):
        if one["number"] in told:
            continue
        late = web.once("GET", f"messages/{one['number']}")
        if late and late.get("state") not in (None, one["state"]):
            game.write("late", number=one["number"], state=late["state"], turn=late.get("turn"),
                       text=late.get("text"))
    did = game.of("did")
    end = game.write("end", why=why, reached=board.over, character=board.character,
                     messages=len(game.of("send")),
                     accepted=sum(one["status"] == 200 for one in did),
                     refused=sum(one["status"] != 200 for one in did),
                     bought=bought_beside(game.head["task"], did),
                     others=sum(one["others"] for one in game.of("turn")))
    return {name: value for name, value in end.items() if name not in ("line", "character")}


def ready(web):
    talk = web.talk()
    if talk["takes"] != "messages" or not talk["run"]:
        raise Stop(f"the agent takes no message now: it is {talk['agent']['state']}, "
                   f"and it takes {talk['takes']}")
    if talk["under_way"] is not None:
        raise Stop("a message of this program is under way already")
    return talk


def start(hold, path, web, server, task, name, build):
    goal(task)
    talk = ready(web)
    character = server.make(name, task["character"])
    game = hold(path, fresh=True)
    game.write("game", version=1, name=name, run=talk["run"], agent=talk["agent"]["name"],
               task=task, start=task["character"], character=character, **build)
    return game.place()


def same_build(head, build):
    if head["digest"] != build["digest"]:
        raise Stop("the game was played on another build of the server, whose answers may differ")


def carry_on(hold, first, path, web, server, through, changed):
    """The head and the past of a second game, whose agent a person has played on from turn
    `through` with a changed message. Its first reply is there already."""
    at = message_after(first.lines, through)
    recorded = first.lines[at]["text"]
    why = unfair(recorded, changed)
    if why:
        raise Stop("the changed message is not fair: " + why)
    board, _ = set_back(server, first.lines, through)
    if board.message() != recorded:
        raise Stop("the second game does not stand where the first one stood")
    while True:
        talk = web.talk()
        turn = talk["last_turn"] or {}
        if talk["run"] == first.head["run"] or not talk["run"]:
            raise Stop("the agent is not in a second run")
        if talk["takes"] == "later" or turn.get("state") == "waiting":
            time.sleep(web.PAUSE)
            continue
        break
    if (turn.get("by") or {}).get("kind") != "played_on" or turn_of(turn) != through + 1:
        raise Stop(f"the last turn of this run is not the one played on from turn {through}")
    if turn["state"] == "gone":
        # Read as a reply with no action, it would tell the agent what it did not do.
        raise Stop("the first reply of the second run is not there to read")
    head = {name: value for name, value in first.head.items() if name != "line"}
    second = hold(path, fresh=True)
    second.write("game", **{**head, "run": talk["run"], "through": through,
                            "from": {"run": first.head["run"], "through": through,
                                     "changed": changed}})
    for one in first.lines[1:at]:
        if one["line"] == "did":
            second.write("did", **{k: v for k, v in one.items() if k != "line"}, first=True)
    take(second, turn, None)
    return second.place()


# ---------------------------------------------------------------- the command

def main(arguments):
    parser = argparse.ArgumentParser(usage=__doc__, add_help=False)
    parser.add_argument("verb", choices=("start", "go", "back", "fair", "on"))
    parser.add_argument("game")
    parser.add_argument("second", nargs="?")
    for name in ("task", "name", "changed", "web", "key", "ca", "server", "python"):
        parser.add_argument(f"--{name}")
    parser.add_argument("--through", type=int)
    parser.add_argument("--port", type=int)
    parser.add_argument("--most", type=int, default=200)
    ask = parser.parse_args(arguments)
    needs = {"start": ("task", "name", "web", "key", "server", "python"),
             "go": ("web", "key", "server", "python"), "back": ("server", "python"),
             "fair": ("through", "changed"),
             "on": ("second", "through", "changed", "web", "key", "server", "python")}[ask.verb]
    lacks = [name for name in needs if getattr(ask, name) is None]
    if lacks or (ask.second and ask.verb != "on"):
        parser.error("it lacks " + ", ".join(lacks) if lacks else "one game is named")
    if ask.name and not re.fullmatch(r"[a-zA-Z0-9_-]{3,12}", ask.name):
        parser.error("--name is 3 to 12 letters, digits, - or _")
    port = ask.port or (8001 if ask.verb == "back" else 8000)
    games = []

    def hold(path, fresh=False):
        games.append(Game(path, fresh))
        return games[-1]

    try:
        if ask.verb == "fair":
            game = hold(ask.game)
            with open(ask.changed) as file:
                changed = file.read().rstrip("\n")
            why = unfair(game.lines[message_after(game.lines, ask.through)]["text"], changed)
            print(json.dumps({"fair": why is None, "why": why}))
            return 1 if why else 0
        build = {"digest": digest_of(ask.server), "commit": commit_of(ask.server)}
        server = lambda: Server(ask.server, ask.python, port)
        if ask.verb == "back":
            game = hold(ask.game)
            same_build(game.head, build)
            with server() as stands:
                board, given = set_back(stands, game.lines, ask.through)
            print(json.dumps({"same": True, "actions": given, "character": board.character}))
            return 0
        web = Web(ask.web, ask.key, ask.ca)
        if ask.verb == "start":
            with open(ask.task) as file:
                task = json.load(file)
            ready(web)
            with server() as stands:
                game = start(hold, ask.game, web, stands, task, ask.name, build)
        elif ask.verb == "on":
            first = hold(ask.game)
            same_build(first.head, build)
            with open(ask.changed) as file:
                changed = file.read().rstrip("\n")
            with server() as stands:
                game = carry_on(hold, first, ask.second, web, stands, ask.through, changed)
        else:
            game = hold(ask.game)
            same_build(game.head, build)
        with server() as stands:
            print(json.dumps(play(game, web, stands, ask.most)))
        return 0
    except (Stop, OSError, ValueError, KeyError) as why:
        said = str(why) if isinstance(why, Stop) else repr(why)
        print(json.dumps({"stopped": said}), file=sys.stderr)
        return 1
    finally:
        for game in games:
            game.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
