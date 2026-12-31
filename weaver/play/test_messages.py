"""The words of the messages, held by messages.ndjson: one of each form, for a made-up task.

**Another program reads a game from these words**, WeaverAnalysis by its verb `herobench`, and
holds the same file by the same sum. So whoever changes a word in play.py meets this test. They
write the file anew with `python3 test_messages.py --write`, put the new sum here, and tell
WeaverAnalysis, which reads no message of another form until it is taught."""
import hashlib, json, os, sys, unittest
import play

FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "messages.ndjson")
SUM = "576da337d6713e143f31a030150bb03894c678be372de4e7b880ee76a893ca9e"

NONE = {f"{what}_{e}": 0 for what in ("attack", "dmg", "res") for e in play.ELEMENTS}
CHARACTER = {**{f"{slot}_slot": "" for slot in play.SLOTS}, **NONE,
             **{f"{skill}_level": 1 for skill in play.SKILLS},
             "x": 0, "y": 0, "hp": 120, "level": 3, "inventory": []}


def place(x, y, kind, code):
    return {"x": x, "y": y, "content": {"type": kind, "code": code}}


def monster(code, name, drops, **more):
    return {**NONE, "code": code, "name": name, "hp": 30,
            "drops": [{"code": drop} for drop in drops], **more}


ORE = {"code": "plum_ore", "subtype": "mining", "level": 1}
STRING = {"code": "odd_string", "subtype": "grand_exchange"}
SPOON = {"code": "plum_spoon", "type": "weapon", "level": 2,
         "effects": [{"name": "attack_air", "value": 4}, {"name": "haste", "value": -1}],
         "craft": {"skill": "weaponcrafting", "level": 1,
                   "items": [{"code": "plum_ore", "quantity": 3},
                             {"code": "odd_string", "quantity": 1}]}}
CRAFT = {"crafting_tree": {"code": "plum_spoon"},
         "task_info": {"Craftable items": [SPOON], "Resources": [ORE, STRING],
                       "Locations": [place(1, -1, "resource", "plum_rocks"),
                                     place(2, 0, "workshop", "weaponcrafting"),
                                     place(-3, 4, "grand_exchange", "grand_exchange")]}}
FIGHT = {"monster_name": "Paper Goose",
         "task_info": {"Craftable items": [SPOON], "Resources": [ORE, STRING],
                       "Monsters": [monster("paper_goose", "Paper Goose",
                                            ["odd_string", "goose_ink"],
                                            attack_air=5, res_fire=-10, res_air=20),
                                    monster("tin_moth", "Tin Moth", [])],
                       "Locations": [place(1, -1, "monster", "paper_goose"),
                                     place(2, 0, "workshop", "weaponcrafting")]}}
# The three sentences that play() puts after the last line of a game.
DONE, NOT_DONE = " The task is done.", " The task is not done."
OVER = " The game is over, and no action is needed."


def did(action, accepted=True, **answer):
    return {"kind": "did", "action": action, "accepted": accepted, "answer": answer}


def bag(**held):
    return [{"code": code, "quantity": count} for code, count in held.items()]


def message(task, last, tile=None, **now):
    lines = play.facts(task, {**CHARACTER, **now}, {"content": tile})
    return "\n".join([play.last_line(last), *lines, *play.HOW])


def messages():
    rocks = {"type": "resource", "code": "plum_rocks"}
    workshop = {"type": "workshop", "code": "weaponcrafting"}
    exchange = {"type": "grand_exchange", "code": "grand_exchange"}
    goose = {"type": "monster", "code": "paper_goose"}
    far = {"message": "Destination (3,0) is not adjacent. Move one tile."}
    unread = lambda held: message(CRAFT, {"kind": "unread", "held": held})
    return {
        "new": message(CRAFT, {"kind": "new"}),
        "taken": message(CRAFT, did("move 1 0"), x=1),
        "refused": message(CRAFT, did("move 3 0", False, error=far), x=1),
        "on a resource": message(CRAFT, did("move 1 -1"), rocks, x=1, y=-1),
        "with a bag": message(CRAFT, did("gather 3"), rocks, x=1, y=-1, mining_level=2,
                              inventory=bag(plum_ore=3, odd_string=1)),
        "at a workshop": message(CRAFT, did("move 2 0"), workshop, x=2,
                                 inventory=bag(plum_ore=3)),
        "at the exchange": message(CRAFT, did("buy odd_string 1"), exchange, x=-3, y=4,
                                   inventory=bag(odd_string=1)),
        "no action": unread(0),
        "the word alone": unread(1),
        "three actions": unread(3),
        "cut": message(CRAFT, {"kind": "cut"}),
        "stopped": message(CRAFT, {"kind": "stopped"}),
        "no reply": message(CRAFT, {"kind": "no_reply"}),
        "too many": message(CRAFT, {"kind": "too_many"}),
        "reached": play.last_line(did("craft plum_spoon 1")) + DONE + OVER,
        "not reached": play.last_line(did("move 1 0")) + NOT_DONE + OVER,
        "a fight": message(FIGHT, {"kind": "new"}, weapon_slot="wooden_leaf", attack_air=3,
                           dmg_air=5),
        "a lost fight": message(FIGHT, did("fight", fight={"result": "loss"}), hp=1),
        "all worn": message(FIGHT, did("equip helmet tin_hat"), goose, x=1, y=-1, res_earth=-2,
                            **{f"{slot}_slot": "tin_hat" for slot in play.SLOTS}),
    }


WRITTEN = "".join(json.dumps({"name": name, "text": text}) + "\n"
                  for name, text in messages().items())


class Messages(unittest.TestCase):
    def test_the_messages_are_the_ones_that_are_read_elsewhere(self):
        with open(FILE, "rb") as file:
            held = file.read()
        self.assertEqual(held.decode(), WRITTEN)
        self.assertEqual(hashlib.sha256(held).hexdigest(), SUM)
        # play() holds these in its own code, and no function gives them.
        with open(play.__file__) as file:
            code = file.read()
        for sentence in (DONE, NOT_DONE, OVER):
            self.assertIn(f'"{sentence}"', code)

    def test_no_line_of_a_message_can_be_added_to_one(self):
        """**Every fact and every outcome that the driver writes is refused as an added line**,
        so one whose words change is met here. Made of the messages themselves: each line of
        them with other names in it, put into another message."""
        first = messages()["new"]
        lines = {line for text in messages().values() for line in text.split("\n")}
        lines = {line.replace("plum", "iron").replace("odd", "blue") for line in lines - set(play.HOW)}
        self.assertGreater(len(lines), 30)
        for line in sorted(lines):
            self.assertIsNotNone(play.unfair(first, f"{line}\n{first}"), line)


if __name__ == "__main__":
    if sys.argv[1:] == ["--write"]:
        with open(FILE, "w") as file:
            file.write(WRITTEN)
        print(hashlib.sha256(WRITTEN.encode()).hexdigest())
    else:
        unittest.main()
