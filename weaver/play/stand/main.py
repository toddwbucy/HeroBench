"""A stand-in for the game's server, written from reading the real one at 32c1e0f4: the same
roads, statuses, words and members, over a small world of its own. No line is copied."""
import json, re, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
S = ("mining","woodcutting","fishing","weaponcrafting","gearcrafting","jewelrycrafting","cooking")
L = ("weapon","shield","helmet","body_armor","leg_armor","boots","ring1","ring2","amulet",
     "artifact1","artifact2","artifact3","consumable1","consumable2")
E = ("fire","earth","water","air")
MAP = {(1,0):("resource","ash_tree"),(2,0):("workshop","weaponcrafting"),(0,1):("monster","chicken"),
       (1,1):("grand_exchange","grand_exchange"),(0,2):("monster","lich")}
RES = {"ash_tree":("ash_wood","woodcutting",1)}
CRAFT = {"wooden_staff":("weaponcrafting",1,{"ash_wood":4,"wooden_stick":1})}
MON = {"chicken":(60,4),"lich":(1500,600)}
DROP = {"chicken":["egg"],"lich":["lich_crown"]}
who, log = {}, []
def new(name, skin, data):
    c = {"name":name,"skin":skin,"level":1,"xp":0,"max_xp":150}
    for s in S: c |= {s+"_level":1,s+"_xp":0,s+"_max_xp":150}
    c["hp"]=100
    for a in ("attack","dmg","res"): c |= {f"{a}_{e}":0 for e in E}
    c |= {"x":0,"y":0}
    for s in L:
        c[s+"_slot"]=""
        if s.startswith("consumable"): c[s+"_slot_quantity"]=0
    c |= {k:v for k,v in data.items() if k in c}; c["inventory"]=[dict(i) for i in data.get("inventory",[])]
    return c
def add(c, code, n):
    for i in c["inventory"]:
        if i["code"]==code:
            i["quantity"]+=n
            if i["quantity"]<=0: c["inventory"].remove(i)
            return
    c["inventory"].append({"code":code,"quantity":n})
def has(c, code): return next((i["quantity"] for i in c["inventory"] if i["code"]==code),0)
def tile(x,y):
    if abs(x)>9 or abs(y)>9: return None
    k=MAP.get((x,y)); return {"name":"Forest","skin":"f1","x":x,"y":y,"content":{"type":k[0],"code":k[1]} if k else None}
def no(code, why): return code, {"error":{"code":code,"message":why}}
def act(c, verb, b):
    k = (tile(c["x"],c["y"]) or {}).get("content") or {}
    if verb=="move":
        t=tile(b["x"],b["y"])
        if not t: return no(404,"Map not found.")
        if max(abs(c["x"]-b["x"]),abs(c["y"]-b["y"]))>1: return no(489,f"Destination ({b['x']},{b['y']}) is not adjacent to current position ({c['x']},{c['y']}). Move one tile at a time (Chebyshev distance <= 1).")
        if (c["x"],c["y"])==(b["x"],b["y"]): return no(490,"Character already at destination.")
        c["x"],c["y"]=b["x"],b["y"]; return 200,{"destination":t,"character":c}
    if verb=="gathering":
        if k.get("type")!="resource": return no(598,"Resource not found on this map.")
        code,skill,_=RES[k["code"]]; add(c,code,b); c[skill+"_xp"]+=b
        return 200,{"details":{"xp":b,"items":[{"code":code,"quantity":1}]*b},"character":c}
    if verb=="crafting":
        if b["code"] not in CRAFT: return no(404,"Craft not found.")
        skill,lv,need=CRAFT[b["code"]]; q=b["quantity"]
        ok=[k.get("type")=="workshop" and k["code"]==skill, c[skill+"_level"]>=lv, all(has(c,i)>=n*q for i,n in need.items())]
        if not all(ok): return no(500,{"errors":dict(zip(("on_workshop_tile","needed_skill_level","enough_items_for_craft"),ok)),"workshop":{},"skill_level":{"skill":skill,"needed":lv,"current":c[skill+"_level"]},"missing_items":[]})
        for i,n in need.items(): add(c,i,-n*q)
        add(c,b["code"],q); return 200,{"details":{"xp":9,"items":[{"code":b["code"],"quantity":q}]},"character":c}
    if verb=="buy":
        if k.get("type")!="grand_exchange": return no(598,"Grand-exchange not found on this map.")
        add(c,b["code"],b["quantity"]); return 200,{"item":b,"character":c}
    if verb=="equip":
        s=b["slot"]+"_slot"
        if c[s]: return no(491,"Slot is not empty.")
        if not has(c,b["code"]): return no(478,"Missing item or insufficient quantity.")
        add(c,b["code"],-1); c[s]=b["code"]; c["attack_earth"]+=30; return 200,{"slot":b["slot"],"item":{"code":b["code"]},"character":c}
    if verb=="unequip":
        s=b["slot"]+"_slot"
        if not c[s]: return no(491,"Slot is empty.")
        add(c,c[s],1); i=c[s]; c[s]=""; c["attack_earth"]-=30; return 200,{"slot":b["slot"],"item":{"code":i},"character":c}
    if verb=="fight":
        if k.get("type")!="monster": return no(598,"Monster not found on this map.")
        hp,hit=MON[k["code"]]; mine=c["hp"]; dmg=sum(c["attack_"+e] for e in E); n=0
        while n<50:
            n+=1; hp-=dmg
            if hp<=0: break
            mine-=hit
            if mine<=0: break
        win=hp<=0
        if win: [add(c,d,1) for d in DROP[k["code"]]]
        else: c["x"]=c["y"]=0
        return 200,{"fight":{"result":"win" if win else "lose","xp":1,"drops":[],"turns":n,"logs":[]},"character":c}
class H(BaseHTTPRequestHandler):
    protocol_version="HTTP/1.1"
    def log_message(self,*a): pass
    def out(self,s,o):
        b=json.dumps(o,separators=(",",":")).encode() if not isinstance(o,bytes) else o
        self.send_response(s); self.send_header("Content-Length",str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        m=re.fullmatch(r"/maps/(-?\d+)/(-?\d+)",self.path)
        if m: t=tile(int(m[1]),int(m[2])); return self.out(*(200,t) if t else no(404,"Map not found."))
        c=who.get(self.path.split("/")[-1]); self.out(*(200,c) if c else no(404,"Character not found."))
    def do_POST(self):
        b=json.loads(self.rfile.read(int(self.headers["Content-Length"] or 0)) or "null")
        if self.path=="/characters/create_custom":
            if b["name"] in who: return self.out(*no(494,"Name already used."))
            who[b["name"]]=new(b["name"],b["skin"],b["char_data"]); return self.out(200,who[b["name"]])
        _,_,n,_,v=self.path.split("/"); self.out(*act(who[n],v,b))
ThreadingHTTPServer((sys.argv[2] if len(sys.argv)>2 else "127.0.0.1",int(sys.argv[1])),H).serve_forever()
