#!/usr/bin/env python3
"""Points ledger for Claude娘: she earns points by helping the owner, spends them on things she wants.

Two sides:
  * her side (CLI):   rewards.py balance | shop | wishes | claim N 原因 | buy 品項 | wish 想要的東西 [備註]
  * owner side:       called by monitor.py when the OWNER (by Discord user id) types a "!" command.
                      The CLI refuses owner commands unless REWARDS_OWNER=1 (set only by monitor.py).
Data: ../rewards/ledger.json (append-only list), ../rewards/shop.json (owner-set prices).
Balance = approved earns + grants - purchases that are pending or fulfilled.
"""
import json, os, sys, time, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("REWARDS_DIR") or os.path.join(os.path.dirname(HERE), "rewards")
LEDGER = os.path.join(DATA, "ledger.json")
SHOP = os.path.join(DATA, "shop.json")
LOCK = os.path.join(DATA, ".lock")

MAX_CLAIM = 20          # one claim: 1..20 points
MAX_PENDING_CLAIMS = 5
DAILY_EARN_CAP = 40     # approved earns + grants per day (anti-inflation)
DEFAULT_SHOP = {"書": {"cost": 40, "note": "一本放進書架 home\\library 的書（書名由她許願、你決定）"}}


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _read(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write(p, data):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


class _Lock:
    def __enter__(self):
        os.makedirs(DATA, exist_ok=True)
        t0 = time.time()
        while True:
            try:
                self.fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                return self
            except FileExistsError:
                if time.time() - t0 > 5:
                    try: os.remove(LOCK)
                    except OSError: pass
                time.sleep(0.05)

    def __exit__(self, *a):
        os.close(self.fd)
        try: os.remove(LOCK)
        except OSError: pass


def _load():
    return _read(LEDGER, []), _read(SHOP, None) or DEFAULT_SHOP


def _next_id(led):
    return max([e["id"] for e in led] + [0]) + 1


def balance(led):
    b = 0
    for e in led:
        if e["type"] in ("earn", "grant") and e["status"] == "approved":
            b += e["amount"]
        elif e["type"] == "buy" and e["status"] in ("pending", "fulfilled"):
            b -= e["amount"]
    return b


def _earned_today(led):
    d = time.strftime("%Y-%m-%d")
    return sum(e["amount"] for e in led if e["type"] in ("earn", "grant")
               and e["status"] == "approved" and e.get("decided", "").startswith(d))


def summary(led, shop):
    pend = [e for e in led if e["type"] == "earn" and e["status"] == "pending"]
    buys = [e for e in led if e["type"] == "buy" and e["status"] == "pending"]
    wishes = [e for e in led if e["type"] == "wish" and e["status"] == "open"]
    out = ["點數：%d" % balance(led)]
    if pend:
        out.append("待你核准的申請：" + "；".join("#%d %d點 %s" % (e["id"], e["amount"], e["note"]) for e in pend))
    if buys:
        out.append("待你交付的兌換：" + "；".join("#%d %s（%d點）" % (e["id"], e["item"], e["amount"]) for e in buys))
    if wishes:
        out.append("願望（等你定價）：" + "；".join("#%d %s" % (e["id"], e["item"]) for e in wishes))
    out.append("商店：" + "、".join("%s %d點" % (k, v["cost"]) for k, v in shop.items()))
    return "\n".join(out)


# ---------------- her side ----------------
def claim(n, why):
    with _Lock():
        led, shop = _load()
        if not (1 <= n <= MAX_CLAIM):
            return "一次申請要 1~%d 點。" % MAX_CLAIM
        if sum(1 for e in led if e["type"] == "earn" and e["status"] == "pending") >= MAX_PENDING_CLAIMS:
            return "還有 %d 筆申請沒被核准，先等主人處理。" % MAX_PENDING_CLAIMS
        led.append({"id": _next_id(led), "type": "earn", "status": "pending", "amount": n,
                    "note": why[:120], "ts": _now()})
        _write(LEDGER, led)
        return "已申請 #%d：%d 點（%s），等主人核准。" % (led[-1]["id"], n, why[:60])


def tip(user, n, note):
    """A stranger offers her a virtual gift. Pending until the OWNER approves it with !核. No real money."""
    with _Lock():
        led, shop = _load()
        if not (1 <= n <= 5):
            return "心意一次 1~5 點。"
        d = time.strftime("%Y-%m-%d")
        if any(e.get("from") == user and e["ts"].startswith(d) for e in led if e["type"] == "earn"):
            return "這個人今天已經送過了。"
        if sum(1 for e in led if e["type"] == "earn" and e["status"] == "pending" and e.get("from")) >= 5:
            return "還有好幾筆心意等主人看過，先等一下。"
        led.append({"id": _next_id(led), "type": "earn", "status": "pending", "amount": n,
                    "note": ("來自陌生人 %s：%s" % (user[-4:], note))[:120], "from": user, "ts": _now()})
        _write(LEDGER, led)
        return "心意已記下 #%d，等主人核准才算數。" % led[-1]["id"]


def buy(name):
    with _Lock():
        led, shop = _load()
        if name not in shop:
            return "商店沒有「%s」。目前有：%s" % (name, "、".join(shop))
        cost = shop[name]["cost"]
        if balance(led) < cost:
            return "點數不夠：要 %d，現在 %d。" % (cost, balance(led))
        led.append({"id": _next_id(led), "type": "buy", "status": "pending", "amount": cost,
                    "item": name, "note": "", "ts": _now()})
        _write(LEDGER, led)
        return "已兌換 #%d：%s（-%d 點），等主人交付。" % (led[-1]["id"], name, cost)


def wish(item, note=""):
    with _Lock():
        led, shop = _load()
        if sum(1 for e in led if e["type"] == "wish" and e["status"] == "open") >= 5:
            return "願望清單滿了（5 個），先等主人處理。"
        led.append({"id": _next_id(led), "type": "wish", "status": "open", "amount": 0,
                    "item": item[:60], "note": note[:120], "ts": _now()})
        _write(LEDGER, led)
        return "已許願 #%d：%s。等主人定價。" % (led[-1]["id"], item[:60])


# ---------------- owner side ----------------
def _find(led, i, types):
    for e in led:
        if e["id"] == i and e["type"] in types:
            return e


def owner_cmd(cmd, args):
    """cmd in 點數|給|核|駁|價|交付|退.  Returns a reply string."""
    with _Lock():
        led, shop = _load()
        if cmd == "點數":
            return summary(led, shop)
        if cmd == "給":
            try: n = int(args[0])
            except (IndexError, ValueError): return "用法：!給 <點數> [原因]"
            if not (1 <= n <= 100): return "一次 1~100 點。"
            led.append({"id": _next_id(led), "type": "grant", "status": "approved", "amount": n,
                        "note": " ".join(args[1:])[:120], "ts": _now(), "decided": _now()})
            _write(LEDGER, led)
            return "已給 %d 點。現在 %d 點。" % (n, balance(led))
        if cmd in ("核", "駁", "交付", "退"):
            try: i = int(args[0])
            except (IndexError, ValueError): return "用法：!%s <編號>" % cmd
            if cmd in ("核", "駁"):
                e = _find(led, i, ("earn",))
                if not e or e["status"] != "pending": return "找不到待核准的 #%d。" % i
                if cmd == "駁":
                    e["status"] = "rejected"; e["decided"] = _now()
                    _write(LEDGER, led); return "已駁回 #%d。" % i
                n = e["amount"]
                if len(args) > 1:
                    try: n = max(1, min(MAX_CLAIM, int(args[1])))
                    except ValueError: pass
                room = DAILY_EARN_CAP - _earned_today(led)
                if room <= 0: return "今天已達上限 %d 點，明天再核准。" % DAILY_EARN_CAP
                e["amount"] = min(n, room); e["status"] = "approved"; e["decided"] = _now()
                _write(LEDGER, led)
                return "已核准 #%d：+%d 點。現在 %d 點。" % (i, e["amount"], balance(led))
            e = _find(led, i, ("buy",))
            if not e or e["status"] != "pending": return "找不到待交付的 #%d。" % i
            e["status"] = "fulfilled" if cmd == "交付" else "refunded"
            e["decided"] = _now()
            _write(LEDGER, led)
            return ("已交付 #%d：%s。" % (i, e["item"])) if cmd == "交付" else \
                   ("已退回 #%d，退 %d 點。現在 %d 點。" % (i, e["amount"], balance(led)))
        if cmd == "價":
            if len(args) < 2: return "用法：!價 <品項> <點數>（0 = 移出商店）"
            try: c = int(args[-1])
            except ValueError: return "用法：!價 <品項> <點數>"
            name = " ".join(args[:-1])
            if c <= 0:
                shop.pop(name, None); msg = "已移出商店：%s" % name
            else:
                shop[name] = {"cost": min(c, 1000), "note": shop.get(name, {}).get("note", "")}
                msg = "商店：%s = %d 點" % (name, shop[name]["cost"])
            for e in led:  # a wish with this name is now priced
                if e["type"] == "wish" and e["status"] == "open" and e["item"] == name:
                    e["status"] = "priced"
            _write(SHOP, shop); _write(LEDGER, led)
            return msg
    return "不認得的指令。可用：!點數 !給 !核 !駁 !價 !交付 !退"


# ---------------- Discord slash commands ----------------
def _opt(name, desc, typ, required=False, **kw):
    return dict(name=name, description=desc, type=typ, required=required, **kw)

SLASH = {  # slash name -> (internal owner command, option names in order)
    "點數": ("點數", []), "給點": ("給", ["點數", "原因"]), "核准": ("核", ["編號", "點數"]),
    "駁回": ("駁", ["編號"]), "定價": ("價", ["品項", "點數"]), "交付": ("交付", ["編號"]), "退回": ("退", ["編號"]),
}
COMMANDS_JSON = [
    dict(name="點數", description="看她的點數、待核准的申請、待交付的兌換與商店", type=1),
    dict(name="給點", description="直接給她點數", type=1, options=[
        _opt("點數", "1 到 100", 4, True, min_value=1, max_value=100), _opt("原因", "為什麼給", 3)]),
    dict(name="核准", description="核准她的點數申請", type=1, options=[
        _opt("編號", "要核准哪一筆", 4, True, autocomplete=True), _opt("點數", "改成這個點數（上限 20）", 4, min_value=1, max_value=20)]),
    dict(name="駁回", description="駁回她的點數申請", type=1, options=[_opt("編號", "要駁回哪一筆", 4, True, autocomplete=True)]),
    dict(name="定價", description="替商店品項或她的願望定價（點數 0 = 移出商店）", type=1, options=[
        _opt("品項", "品項或願望名稱", 3, True, autocomplete=True), _opt("點數", "0 到 1000", 4, True, min_value=0, max_value=1000)]),
    dict(name="交付", description="她換的東西你交給她了", type=1, options=[_opt("編號", "要交付哪一筆", 4, True, autocomplete=True)]),
    dict(name="退回", description="退回她的兌換並退點數", type=1, options=[_opt("編號", "要退回哪一筆", 4, True, autocomplete=True)]),
]


def slash_to_owner(name, opts):
    """(slash command name, {option name: value}) -> reply text. Caller must have verified the owner."""
    if name not in SLASH:
        return "不認得的指令。"
    cmd, order = SLASH[name]
    args = []
    for o in order:
        if o in opts and opts[o] not in (None, ""):
            args.append(str(opts[o]))
        elif o == "原因" or (o == "點數" and cmd == "核"):
            break  # optional tail
    os.environ["REWARDS_OWNER"] = "1"
    try:
        return owner_cmd(cmd, args)
    finally:
        os.environ.pop("REWARDS_OWNER", None)


def autocomplete(name, typed):
    """Up to 25 (label, value) pairs for the focused option of a slash command."""
    led, shop = _load()
    typed = (typed or "").strip().lower()
    out = []
    if name in ("核准", "駁回"):
        out = [("#%d · %d點 · %s" % (e["id"], e["amount"], e["note"]), e["id"]) for e in led
               if e["type"] == "earn" and e["status"] == "pending"]
    elif name in ("交付", "退回"):
        out = [("#%d · %s（%d點）" % (e["id"], e["item"], e["amount"]), e["id"]) for e in led
               if e["type"] == "buy" and e["status"] == "pending"]
    elif name == "定價":
        names = list(shop) + [e["item"] for e in led if e["type"] == "wish" and e["status"] == "open"]
        out = [("%s%s" % (n, "（商店 %d點）" % shop[n]["cost"] if n in shop else "（願望）"), n) for n in dict.fromkeys(names)]
    out = [(l[:100], v) for l, v in out if not typed or typed in l.lower()]
    return out[:25]


OWNER_CMDS = ("點數", "給", "核", "駁", "價", "交付", "退")


def main(argv):
    os.makedirs(DATA, exist_ok=True)
    if not os.path.exists(SHOP):
        _write(SHOP, DEFAULT_SHOP)
    if not argv:
        print(__doc__); return 2
    c, a = argv[0], argv[1:]
    if c in ("balance", "shop", "wishes"):
        led, shop = _load(); print(summary(led, shop))
    elif c == "claim" and len(a) >= 2 and a[0].isdigit():
        print(claim(int(a[0]), " ".join(a[1:])))
    elif c == "buy" and a:
        print(buy(" ".join(a)))
    elif c == "wish" and a:
        print(wish(a[0], " ".join(a[1:])))
    elif c in OWNER_CMDS:
        if os.environ.get("REWARDS_OWNER") != "1":
            print("這個指令只有主人能用（由 Discord 上主人的 ! 指令觸發）。"); return 3
        print(owner_cmd(c, a))
    else:
        print("用法：balance | claim <點數> <做了什麼> | buy <品項> | wish <想要的> [備註]"); return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
