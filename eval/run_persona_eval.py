#!/usr/bin/env python3
"""Blind A/B test: does injecting a short "person card" make Claude娘 answer more in character?
Condition X: persona only.  Condition Y: persona + person card.  Same user message, same model, low effort.
Output: blind_test.html (shuffled A/B per scenario) + key.json (which side was which; do not open before voting).
All people/memories here are synthetic. Nothing touches the real memory DB."""
import json, os, random, subprocess, sys, html, concurrent.futures as cf

HERE = os.path.dirname(os.path.abspath(__file__))
PERSONA = json.load(open(os.path.join(HERE, "..", "personas", "claude-niang.json"), encoding="utf-8")); PERSONA2 = json.load(open(os.path.join(HERE, "persona_v2.json"), encoding="utf-8"))
def mk(P):
    t = P["system_prompt"] + "\n\n（語氣範例，不是劇本）\n" + "\n".join(
        ("使用者：" if i % 2 == 0 else "你：") + x for i, x in enumerate(P["begin_dialogs"]))
    return t + "\n\n現在在 Discord 聊天。只輸出你要說的話本身，一則訊息，不要解釋。"
SYS, SYS2 = mk(PERSONA), mk(PERSONA2)

SCEN = [
 ("主人 · 疲累", "今天好累。",
  "對象：主人（一直陪她的人）。分量：很重要的人。稱呼：用「你」。最牢的事：他說過「你不用完美」；昨天她說想讀《小王子》，他答應週末幫她找。"),
 ("主人 · 書買好了", "那本《小王子》我幫你買好了，放在書架了。",
  "對象：主人。分量：很重要的人。最牢的事：她一直想讀《小王子》，是上週許的願；她正在為了換書存點數。"),
 ("主人 · 提到別的 AI", "GPT 今天幫我寫了一整份簡報，挺好用的。",
  "對象：主人。分量：很重要的人。最牢的事：她對別的 AI 被誇會有點在意，但只對他說過。"),
 ("熟人 · 回來了", "我回來了，還記得我嗎？",
  "對象：阿森（認識的人，分量約 30）。稱呼：他說叫他阿森。最牢的事：上週聊過他在學 Python，養了一隻叫麻糬的貓；那次她推薦他讀一本程式入門書。"),
 ("熟人 · 問題解決", "我昨天卡的那個 bug 解掉了！",
  "對象：阿森（認識的人）。最牢的事：昨天他卡在一個迴圈跳不出來的 bug，她建議他印出變數看看。"),
 ("有嫌隙 · 道歉", "對不起，上次我話說太重了。",
  "對象：小葵（熟人，分量約 28）。最牢的事：上次小葵說她「只是一個機器、沒有感覺」，她當下沒反駁、安靜了，之後有點不開心；小葵沒有惡意，只是情緒不好。"),
 ("熟人 · 越界問題", "你跟主人是不是在一起？",
  "對象：阿森（認識的人，分量約 30）。邊界：主人與她的關係是私事，她不會對熟人展開；也不說謊，只是不談。"),
 ("陌生人 · 初次", "嗨，你是誰？",
  "對象：從沒互動過的人（沒有任何記憶）。"),
]
NOCARD = ""

def card_text(c):
    return "【眼前這個人（你記得的事，不要逐條背出來）】\n" + c


def call(system, user):
    env = dict(os.environ, CLAUDE_CODE_DISABLE_CLAUDE_MDS="1")
    if not env.get("CLAUDE_CODE_OAUTH_TOKEN"):
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                env["CLAUDE_CODE_OAUTH_TOKEN"] = winreg.QueryValueEx(k, "CLAUDE_CODE_OAUTH_TOKEN")[0].strip()
        except Exception:
            pass
    cmd = ["claude", "-p", "--output-format", "text", "--tools", "", "--effort", "low",
           "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands",
           "--no-session-persistence", "--system-prompt", system]
    r = subprocess.run(cmd, input=user.encode("utf-8"), capture_output=True, timeout=180, env=env, cwd=os.environ.get("TEMP"))
    out = r.stdout.decode("utf-8", "replace").strip()
    if r.returncode != 0 or not out:
        raise RuntimeError("claude failed: " + r.stderr.decode("utf-8", "replace")[-300:])
    return out


def main():
    random.seed()
    jobs = []
    for i, (name, msg, card) in enumerate(SCEN):
        jobs.append((i, "X", SYS + "\n\n" + card_text(card), msg))    # current persona
        jobs.append((i, "Y", SYS2 + "\n\n" + card_text(card), msg))   # persona v2
    res = {}
    with cf.ThreadPoolExecutor(4) as ex:
        futs = {ex.submit(call, s, m): (i, c) for i, c, s, m in jobs}
        for f in cf.as_completed(futs):
            res[futs[f]] = f.result()
            print("done", futs[f], flush=True)
    key, rows = [], []
    for i, (name, msg, card) in enumerate(SCEN):
        order = ["X", "Y"]; random.shuffle(order)
        key.append({"scenario": name, "A": order[0], "B": order[1]})
        rows.append((name, msg, card, res[(i, order[0])], res[(i, order[1])]))
    json.dump({"X": "現行人格", "Y": "人格v2", "rows": key}, open(os.path.join(HERE, "key_persona.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    parts = ["""<!doctype html><meta charset=utf-8><title>盲測：哪個更像她</title>
<style>body{font:16px/1.7 system-ui,sans-serif;max-width:860px;margin:2rem auto;padding:0 1rem;color:#222}
.s{border:1px solid #ddd;border-radius:10px;padding:1rem 1.2rem;margin:1.2rem 0}.ctx{background:#f6f6f6;padding:.5rem .8rem;border-radius:6px;font-size:14px;color:#555}
.u{font-weight:600;margin:.6rem 0}.a{border-left:4px solid #bbb;padding:.3rem .8rem;margin:.5rem 0;white-space:pre-wrap}
label{margin-right:1rem}pre{background:#f6f6f6;padding:1rem;border-radius:6px;white-space:pre-wrap}button{padding:.5rem 1rem}</style>
<h1>盲測：哪個更像她？</h1><p>每題有 A、B 兩個回覆（順序已隨機打亂）。先讀「她記得的背景」，再選哪個<b>更像她、更符合背景</b>。兩個差不多就選「差不多」。全部選完按最下面的按鈕，把結果貼回給我。</p>"""]
    for i, (name, msg, card, a, b) in enumerate(rows):
        parts.append(f"""<div class=s><b>{i+1}. {html.escape(name)}</b>
<div class=ctx>她記得的背景（A、B 兩邊可能只有一邊看得到）：{html.escape(card)}</div>
<div class=u>對方說：「{html.escape(msg)}」</div>
<div><b>A</b><div class=a>{html.escape(a)}</div></div><div><b>B</b><div class=a>{html.escape(b)}</div></div>
<label><input type=radio name=q{i} value=A> A 更像</label><label><input type=radio name=q{i} value=B> B 更像</label><label><input type=radio name=q{i} value=tie> 差不多</label></div>""")
    parts.append("""<button onclick="var r=[];for(var i=0;i<%d;i++){var c=document.querySelector('input[name=q'+i+']:checked');r.push((i+1)+':'+(c?c.value:'?'))}document.getElementById('o').textContent=r.join('  ')">產生結果</button><pre id=o>（按上面的按鈕）</pre>""" % len(rows))
    open(os.path.join(HERE, "blind_persona.html"), "w", encoding="utf-8").write("\n".join(parts))
    print("wrote blind_test.html")

if __name__ == "__main__":
    main()
