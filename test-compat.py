#!/usr/bin/env python3
"""claude-sessions.py 的相容性測試 —— 驗證它對 Claude Code 的各項假設是否仍成立。

這支測試不測「程式邏輯對不對」，而是測「**Claude Code 還是不是那樣運作**」。
每次 Claude Code 改版後跑一次，就知道要不要跟著修。

用法:
    ./test-compat.py            靜態檢查：唯讀 + help 文字，不花額度、不寫任何檔
    ./test-compat.py --live     額外做動態檢查：派一個拋棄式背景任務驗證 job 生命週期
                                （會花少量額度，結束後自動清除乾淨）
    ./test-compat.py -v         失敗時印出細節

離開碼：0 = 全數通過（SKIP 不算失敗），1 = 有 FAIL。
"""
import sys

# 本測試會 import claude-sessions.py，預設會在旁邊留下 __pycache__/。
# 對「載入一個小模組」而言快取毫無效益，關掉以保持目錄乾淨。
sys.dont_write_bytecode = True

import argparse, importlib.util, json, os, pathlib, re, shutil, subprocess, tempfile, time

HERE = pathlib.Path(__file__).resolve().parent
CLAUDE = pathlib.Path(os.environ.get("CLAUDE_CONFIG_DIR") or pathlib.Path.home() / ".claude")
PROJECTS = CLAUDE / "projects"
HISTORY = HERE / "test-compat-history.jsonl"     # 每次執行的結果，用來跨版本比對

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"
results = []
VERBOSE = False


def check(name, why=""):
    """裝飾器：把函式包成一項檢查。回傳 (狀態, 說明)。"""
    def deco(fn):
        def run():
            try:
                state, detail = fn()
            except Exception as e:
                state, detail = FAIL, f"例外：{type(e).__name__}: {e}"
            results.append((state, name, detail, why))
            mark = {PASS: "✓", FAIL: "✗", SKIP: "–"}[state]
            print(f"  {mark} {name:<44}{detail}")
            if state == FAIL and why and VERBOSE:
                print(f"      影響：{why}")
        run.__name__ = fn.__name__
        return run
    return deco


def load_tool():
    spec = importlib.util.spec_from_file_location("cs", HERE / "claude-sessions.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def claude(*args, timeout=30):
    return subprocess.run(["claude", *args], capture_output=True, text=True, timeout=timeout)


# ─────────────────────── 靜態：磁碟布局 ───────────────────────
@check("projects/ 目錄存在且含 .jsonl", "跨 project 列表整個失效")
def t_projects():
    if not PROJECTS.is_dir():
        return FAIL, f"{PROJECTS} 不存在"
    n = len(list(PROJECTS.glob("*/*.jsonl")))
    return (PASS if n else SKIP), f"{n} 條 transcript"


@check("transcript 是每行一個 JSON 的 JSONL", "整個解析層失效")
def t_jsonl():
    files = sorted(PROJECTS.glob("*/*.jsonl"), key=lambda p: p.stat().st_size)
    if not files:
        return SKIP, "無樣本"
    ok = bad = 0
    for line in files[0].open(encoding="utf-8", errors="replace"):
        line = line.strip()
        if not line:
            continue
        try:
            json.loads(line); ok += 1
        except ValueError:
            bad += 1
    return (PASS if bad == 0 else FAIL), f"{files[0].stem[:8]}：{ok} 行可解析、{bad} 行壞行"


@check("transcript 仍有工具依賴的欄位", "清單會顯示空白名稱／時間")
def t_fields():
    need = {"cwd", "timestamp", "type"}
    nice = {"aiTitle", "sessionKind", "entrypoint", "gitBranch", "version",
            "messageCount", "lastPrompt", "slug", "customTitle"}
    seen = set()
    for f in PROJECTS.glob("*/*.jsonl"):
        for line in f.open(encoding="utf-8", errors="replace"):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                seen |= set(json.loads(line).keys())
            except ValueError:
                pass

    miss_need, miss_nice = need - seen, nice - seen
    if miss_need:
        return FAIL, f"缺少必要欄位 {sorted(miss_need)}"
    return (PASS if not miss_nice else SKIP), (
        f"必要欄位齊備" + (f"；未見 {sorted(miss_nice)}（可能只是本機沒用過）" if miss_nice else ""))


@check("history.jsonl 每行帶 sessionId / project", "刪除時清不掉 prompt 歷史")
def t_history():
    h = CLAUDE / "history.jsonl"
    if not h.exists():
        return SKIP, "檔案不存在"
    keys = set()
    for line in h.read_text(encoding="utf-8", errors="replace").splitlines()[:50]:
        line = line.strip()
        if line.startswith("{"):
            try:
                keys |= set(json.loads(line).keys())
            except ValueError:
                pass
    miss = {"sessionId", "project"} - keys
    return (PASS if not miss else FAIL), (f"欄位齊備（{len(keys)} 種）" if not miss else f"缺 {sorted(miss)}")


@check("以 sessionId 命名的週邊目錄", "刪除會留下孤兒")
def t_sidedirs():
    found = []
    for d in ("file-history", "session-env", "tasks", "todos"):
        p = CLAUDE / d
        if p.is_dir():
            uuidish = [x for x in p.iterdir() if re.fullmatch(r"[0-9a-f-]{36}", x.name)]
            if uuidish:
                found.append(f"{d}({len(uuidish)})")
    return (PASS if found else SKIP), "、".join(found) or "本機目前都空的，無法驗證命名規則"


# ─────────────────────── 靜態：設定 ───────────────────────
@check("settings.json 可讀且 cleanupPeriodDays 為整數", "保留期顯示／修改失效")
def t_settings():
    m = load_tool()
    days, explicit = m.read_cleanup_days()
    if not isinstance(days, int) or days < 1:
        return FAIL, f"讀到 {days!r}"
    return PASS, f"{days} 天（{'明確設定' if explicit else '預設值'}）"


@check("cleanupPeriodDays 最小值仍是 1（0 被拒）", "--cleanup-days 的驗證邏輯需調整")
def t_days_min():
    """直接查 binary 的字串。用 rg -aF（固定字串、常數記憶體）——
    絕不可用 grep -E 的 {0,N} 界限量詞，那會把這台 11 GiB 的機器吃垮。"""
    exe = pathlib.Path(os.environ.get("CLAUDE_CODE_EXECPATH") or "")
    if not exe.is_file():
        cand = sorted((pathlib.Path.home() / ".local/share/claude/versions").glob("*"),
                      key=lambda p: p.stat().st_mtime, reverse=True)
        exe = cand[0] if cand else None
    if not exe or not shutil.which("rg"):
        return SKIP, "找不到 binary 或未安裝 ripgrep"
    r = subprocess.run(["rg", "-aFc", "cleanupPeriodDays must be at least 1", str(exe)],
                       capture_output=True, text=True, timeout=120)
    hit = r.returncode == 0
    return (PASS if hit else FAIL), (
        f"binary 內仍有此限制字串（{exe.name}）" if hit else "限制字串消失，0 可能已被接受")


# ─────────────────────── 靜態：指令介面 ───────────────────────
@check("claude agents --json 輸出可解析的陣列", "執行中狀態、job id 全部讀不到")
def t_agents_json():
    r = claude("agents", "--json", "--all")
    if r.returncode != 0:
        return FAIL, f"離開碼 {r.returncode}：{(r.stderr or '')[:60]}"
    data = json.loads(r.stdout or "[]")
    if not isinstance(data, list):
        return FAIL, f"不是陣列而是 {type(data).__name__}"
    keys = set().union(*(d.keys() for d in data)) if data else set()
    if not data:
        return SKIP, "目前沒有執行中的 session"
    miss = {"sessionId", "kind"} - keys
    return (PASS if not miss else FAIL), (
        f"{len(data)} 筆，欄位 {sorted(keys & {'pid','id','kind','sessionId','status','state','name'})}"
        if not miss else f"缺 {sorted(miss)}")


@check("背景項目有 id 欄位、互動項目沒有", "K 的 stop/kill 分流會走錯")
def t_agents_id():
    data = json.loads(claude("agents", "--json", "--all").stdout or "[]")
    bg = [a for a in data if a.get("kind") == "background"]
    inter = [a for a in data if a.get("kind") == "interactive"]
    if not bg and not inter:
        return SKIP, "無樣本"
    prob = []
    if bg and not all("id" in a for a in bg):
        prob.append("背景項目缺 id")
    if inter and any("id" in a for a in inter):
        prob.append("互動項目竟有 id")
    return (PASS if not prob else FAIL), "、".join(prob) or f"背景 {len(bg)} / 互動 {len(inter)} 筆符合"


@check("隱藏子指令 attach/stop/rm/logs 仍存在", "Enter 開啟、K 停止、R 清 job 失效")
def t_subcommands():
    miss = []
    for c in ("attach", "stop", "rm", "logs"):
        out = claude(c, "--help", timeout=20).stdout or ""
        if not out.startswith(f"Usage: claude {c}"):
            miss.append(c)
    return (PASS if not miss else FAIL), "四個都在" if not miss else f"消失：{miss}"


@check("--no-session-persistence 仍限 --print", "N 鍵若改用 flag 會失效")
def t_nsp():
    out = claude("--help").stdout or ""
    m = re.search(r"--no-session-persistence.{0,400}", out, re.S)
    if not m:
        return FAIL, "flag 消失"
    return (PASS if "only works with --print" in " ".join(m.group(0).split())
            else SKIP), "限制文字仍在" if "only works with --print" in " ".join(m.group(0).split()) else "限制文字改了，可考慮改用 flag"


@check("工具依賴的 flag 仍存在", "對應功能失效")
def t_flags():
    out = claude("--help").stdout or ""
    need = ["--bg", "-p, --print", "-r, --resume", "--fork-session", "-n, --name", "--json"]
    miss = [f for f in need if f not in out]
    return (PASS if not miss else FAIL), "全部在" if not miss else f"消失：{miss}"


@check("claude project purge --dry-run 仍可用", "project 粒度盤點失效")
def t_purge():
    """挑一個「確定有 state」的目錄來測；本測試自己所在的目錄未必有。
    無 state 時該指令會回離開碼 1 並印 No Claude Code project state found，
    那也代表指令本身正常，一併視為通過。"""
    target = None
    for f in PROJECTS.glob("*/*.jsonl"):
        for line in f.open(encoding="utf-8", errors="replace"):
            if '"cwd"' in line:
                try:
                    cwd = json.loads(line).get("cwd")
                except ValueError:
                    cwd = None
                if cwd and pathlib.Path(cwd).is_dir():
                    target = cwd
                break
        if target:
            break
    target = target or str(HERE)
    r = claude("project", "purge", "--dry-run", target, timeout=40)
    out = (r.stdout or "") + (r.stderr or "")
    if "Purge plan" in out:
        return PASS, f"對有 state 的目錄產生 Purge plan"
    if "No Claude Code project state found" in out:
        return PASS, "指令正常（該目錄無 state）"
    return FAIL, f"離開碼 {r.returncode}：{out.strip()[:60]}"


# ─────────────────────── 靜態：工具自身 ───────────────────────
@check("claude-sessions.py 可載入且核心函式在", "工具本身壞了")
def t_tool():
    m = load_tool()
    need = ["load", "scan_jobs", "delete_targets", "orphans", "display_name",
            "stop_session", "remove_job", "clean_env", "read_cleanup_days"]
    miss = [f for f in need if not hasattr(m, f)]
    return (PASS if not miss else FAIL), f"{len(need)} 個函式齊備" if not miss else f"缺 {miss}"


@check("沒有未定義的名稱（全檔靜態掃描）", "程式會在執行到那一行時 NameError 崩潰")
def t_undefined():
    """用 ast 掃出所有被「讀取」的名稱，比對模組全域 + builtins + 各層區域變數。

    白名單式的「核心函式齊備」檢查抓不到這種 bug：它只查你想得到的名字。
    2026-08-18 就是這樣漏掉一次——一個切片式的改寫誤刪了 plan_dir/plan_files，
    直到有人按下 TUI 的 i 才發現。這個檢查改為反向驗證：任何讀得到的名稱都必須有來源。
    """
    import ast as _ast, builtins
    src = (HERE / "claude-sessions.py").read_text(encoding="utf-8")
    tree = _ast.parse(src)
    module_names = {n.name for n in _ast.walk(tree)
                    if isinstance(n, (_ast.FunctionDef, _ast.AsyncFunctionDef, _ast.ClassDef))}
    for n in _ast.walk(tree):
        if isinstance(n, _ast.Assign):
            for tgt in n.targets:
                for sub in _ast.walk(tgt):
                    if isinstance(sub, _ast.Name):
                        module_names.add(sub.id)
        elif isinstance(n, (_ast.Import, _ast.ImportFrom)):
            for a in n.names:
                module_names.add((a.asname or a.name).split(".")[0])
    known = module_names | set(dir(builtins))
    missing = {}
    for fn in _ast.walk(tree):
        if not isinstance(fn, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
            continue
        local = {a.arg for a in fn.args.args + fn.args.kwonlyargs}
        if fn.args.vararg: local.add(fn.args.vararg.arg)
        if fn.args.kwarg: local.add(fn.args.kwarg.arg)
        for n in _ast.walk(fn):
            if isinstance(n, _ast.Name) and isinstance(n.ctx, (_ast.Store, _ast.Del)):
                local.add(n.id)
            elif isinstance(n, (_ast.FunctionDef, _ast.AsyncFunctionDef, _ast.ClassDef)):
                local.add(n.name)
            elif isinstance(n, _ast.ExceptHandler) and n.name:
                local.add(n.name)
            elif isinstance(n, (_ast.comprehension,)):
                for sub in _ast.walk(n.target):
                    if isinstance(sub, _ast.Name): local.add(sub.id)
            elif isinstance(n, _ast.arg):
                local.add(n.arg)
        for n in _ast.walk(fn):
            if isinstance(n, _ast.Name) and isinstance(n.ctx, _ast.Load):
                if n.id not in known and n.id not in local:
                    missing.setdefault(n.id, n.lineno)
    if missing:
        return FAIL, "、".join(f"{k}（第 {v} 行）" for k, v in sorted(missing.items(), key=lambda x: x[1])[:5])
    return PASS, "全檔無未定義名稱"


@check("--list 三語欄位對齊（顯示寬度）", "表格右邊界參差，日文最明顯")
def t_widths():
    """表頭、分隔線、每一資料列的『顯示寬度』必須完全相同。

    f-string 的 :>N / :<N 是按 len() 補的，CJK 是雙寬，所以 '3時間前'（len 4、
    dwidth 7）在 :>10 下會多補 3 欄。中文碰巧每個相對時間都是兩個 CJK 字，
    列與列之間看起來齊，只有日文會露餡——所以三種語言都要驗。
    """
    m = load_tool()
    bad = []
    for lang in ("zh", "en", "ja"):
        r = subprocess.run([sys.executable, str(HERE / "claude-sessions.py"),
                            "--lang", lang, "--list"],
                           capture_output=True, text=True, timeout=60)
        lines = (r.stdout or "").splitlines()
        if len(lines) < 3:
            return SKIP, "無足夠輸出可驗"
        widths = {m.dwidth(lines[0]), m.dwidth(lines[1])}
        widths |= {m.dwidth(l) for l in lines if re.search(r"\b[0-9a-f]{8}\b", l)}
        if len(widths) != 1:
            bad.append(f"{lang}:{sorted(widths)}")
    return (PASS if not bad else FAIL), ("zh / en / ja 三語皆對齊" if not bad
                                         else "寬度不一致 " + "、".join(bad))


@check("TUI 三語欄位對齊（攔截 put）", "TUI 表格右邊界參差")
def t_widths_tui():
    """把 UI 的渲染層抽換掉，直接斷言每一列的顯示寬度。

    不需要 pty、不需要終端機模擬器：用假的 screen 物件建 UI，
    再把 put() 換成記錄器，就能拿到「程式打算畫什麼」。
    --list 那道檢查只涵蓋非互動路徑，TUI 是 put() 逐格畫的，需要各自把關——
    這是 len()≠dwidth 這類 bug 的最後一個出口。
    """
    m = load_tool()
    rows = m.load()
    if len(rows) < 2:
        return SKIP, "session 太少，無法比對列寬"

    # 假螢幕要高到容得下「全部」資料列，否則畫不下的列會被頁尾選單擠掉，
    # 而頁尾本來就不該與表格同寬 —— 那會變成「session 多的機器永遠紅、
    # 少的永遠綠」的環境相依誤報。高度足夠後，斷言也順便涵蓋所有列而非只有第一頁。
    # 分組檢視也要驗：那一路的 project 欄不存在，欄位分隔因此走不同的分支——
    # 只驗平鋪等於放掉一半的版面。群組標題列本來就不同寬，另有專屬檢查，這裡跳過。
    height = len(rows) * 2 + m.CHROME_ROWS + 1

    class FakeScr:
        def getmaxyx(self): return (height, 120)
        def erase(self): pass
        def refresh(self): pass

    bad, seen = [], 0
    for lang, grouped in [(l, g) for l in ("zh", "en", "ja") for g in (False, True)]:
        m.LANG = lang
        ui = m.UI.__new__(m.UI)
        ui.s = FakeScr(); ui.rows = rows; ui.orph = []
        ui.mode = "sessions"; ui.sel = 0; ui.top = 0; ui.query = ""; ui.searching = False
        ui.editing_days = False; ui.daybuf = ""; ui.msg = ""; ui.detail = None
        ui.pending_delete = ui.pending_kill = ui.pending_rm = None
        ui.picked = set(); ui.grouped = grouped; ui.collapsed = set()
        drawn = {}
        ui.put = lambda y, x, txt, a=0: drawn.__setitem__(y, drawn.get(y, "") + txt)
        ui.draw()
        body = height - m.CHROME_ROWS            # 與 draw() 用同一個常數，不各寫一次
        n = len(ui.display())
        widths = {m.dwidth(v) for y, v in drawn.items()
                  if 1 <= y <= 1 + min(n, body)
                  and "▾" not in v and "▸" not in v}
        seen += len(widths)
        if len(widths) != 1:
            bad.append(f"{lang}/{'grp' if grouped else 'flat'}:{sorted(widths)}")
    m.LANG = "zh"
    if bad:
        return FAIL, "寬度不一致 " + "、".join(bad)
    if seen != 6:
        return FAIL, f"斷言空轉：三語 × 平鋪/分組只驗到 {seen}/6 種組合"
    return PASS, "zh / en / ja × 平鋪 / 分組皆對齊（含欄位列）"


@check("TUI 分組標題列欄位邊界（攔截 put）", "分組檢視欄位黏連或 KB 欄參差，跨群組比大小會變慢")
def t_widths_group():
    """分組模式的標題列，驗兩個不變量：欄位間有空白、KB 欄右邊界一致。

    這一列不能沿用「所有列同寬」那道斷言——標題列本來就跟資料列不同寬。
    真正的不變量是「兩個欄位不可貼在一起」，所以改驗欄位邊界。

    路徑用合成值而非現場資料：這個 bug 只在「路徑剛好填滿欄寬」時現形，
    靠本機恰好有那種長度的目錄來觸發，等於把檢查的成敗交給環境。
    最後另外斷言「確實有一列是填滿的」，否則這道檢查會安靜地空轉通過。
    """
    m = load_tool()
    rows = m.load()
    if not rows:
        return SKIP, "本機無 session"

    W = 45                                   # 與 draw() 的 fit(it, 45) 對應
    base = rows[0]
    # (路徑, 該群組的 session 數)；數量要跨位數，否則「KB 欄對齊」那道斷言等於沒驗
    groups = [("/" + "a" * (W - 1), 1),      # 剛好填滿（ASCII）
              ("/" + "b" * (W * 2), 12),     # 溢出被截成 …，且數量為兩位數
              ("/" + "中" * ((W - 1) // 2), 1),   # 剛好填滿（寬字元）
              ("/short", 7)]                 # 未滿，本來就有 padding
    fake = []
    for i, (cwd, n) in enumerate(groups):
        for j in range(n):
            r = dict(base); r["cwd"] = cwd; r["mtime"] = base["mtime"] - i * 100 - j
            fake.append(r)

    height = len(fake) + len(groups) + m.CHROME_ROWS + 1

    class FakeScr:
        def getmaxyx(self): return (height, 120)
        def erase(self): pass
        def refresh(self): pass

    bad, filled, kb_edges, widths_seen = [], 0, set(), set()
    for lang in ("zh", "en", "ja"):
        m.LANG = lang
        pre, _, post = m.STR["grp"][m.LANGS.index(lang)].partition("{n}")
        pat = re.escape(pre) + r"\d+" + re.escape(post)

        ui = m.UI.__new__(m.UI)
        ui.s = FakeScr(); ui.rows = fake; ui.orph = []
        ui.mode = "sessions"; ui.sel = 0; ui.top = 0; ui.query = ""; ui.searching = False
        ui.editing_days = False; ui.daybuf = ""; ui.msg = ""; ui.detail = None
        ui.pending_delete = ui.pending_kill = ui.pending_rm = None
        ui.picked = set(); ui.grouped = True; ui.collapsed = set()
        drawn = {}
        ui.put = lambda y, x, txt, a=0: drawn.__setitem__(y, drawn.get(y, "") + txt)
        ui.draw()

        for y, line in sorted(drawn.items()):
            if "▾" not in line and "▸" not in line:
                continue
            hits = list(re.finditer(pat, line))
            if not hits:
                continue
            i = hits[-1].start()
            if i and line[i - 1] != " ":
                bad.append(f"{lang}:{line[max(0, i - 12):i + 6]!r}")
            # 路徑欄填滿（或被截斷）的那幾列才是這道檢查的標的。
            # 不從畫面反推「前一格是不是空白」——數量欄靠右補了空白之後，
            # 那種推法會把填滿的列誤判成未滿，是靜默失準。改用合成資料本身判定。
            if any(cwd[:12] in line and m.dwidth(cwd) >= W for cwd, _ in groups):
                filled += 1
            # KB 欄是拿來跨群組比大小的，右邊界必須一致（與數量的位數無關）
            kb = line.rfind(" KB")
            if kb >= 0:
                kb_edges.add((lang, m.dwidth(line[:kb + 3])))
            widths_seen.add(len(hits[-1].group().split()[0]))
    m.LANG = "zh"
    if bad:
        return FAIL, "路徑與統計黏連 " + "、".join(bad[:3])
    if not filled:
        return FAIL, "斷言空轉：沒有任何一列的路徑欄是填滿的"
    if len(widths_seen) < 2:
        return FAIL, "斷言空轉：所有群組的 session 數位數相同，驗不到 KB 欄對齊"
    per_lang = {}
    for lang, edge in kb_edges:
        per_lang.setdefault(lang, set()).add(edge)
    off = [f"{l}:{sorted(v)}" for l, v in per_lang.items() if len(v) != 1]
    if off:
        return FAIL, "KB 欄右邊界不一致 " + "、".join(off)
    return PASS, (f"zh / en / ja 欄位邊界與 KB 欄對齊正常"
                  f"（{filled} 列填滿情境，數量位數 {sorted(widths_seen)}）")


@check("殘留檢視類型欄不黏連（攔截 put）", "殘留檢視的類型欄與下一欄黏在一起")
def t_widths_orphan():
    """殘留檢視三種列（程序／job／空 project）的類型欄後面必須有空白。

    這一欄踩過同一個坑：日文的「プロセス」顯示寬度剛好等於欄寬，`fit()` 填滿之後
    就跟 pid 黏在一起，而中英文因為字短永遠看不到。三種列各自不同寬，
    所以驗的一樣是欄位邊界而非總寬。

    資料是合成的：本機不見得三種殘留都有，靠現場資料會讓這道檢查時綠時空轉。
    """
    m = load_tool()
    fake = [{"type": "proc", "pid": 4242, "tty": "", "cmd": "claude", "why": "x"},
            {"type": "job", "job": "3cb79623", "state": "done", "size": 1, "why": "y"},
            {"type": "project", "dir": "/x/-home-a", "cwd": "/home/a",
             "mem": False, "size": 0, "why": "z"}]
    keys = {"proc": "k_proc", "job": "k_job", "project": "k_proj"}
    height = len(fake) + m.CHROME_ROWS + 1

    class FakeScr:
        def getmaxyx(self): return (height, 120)
        def erase(self): pass
        def refresh(self): pass

    bad, seen = [], set()
    for lang in ("zh", "en", "ja"):
        m.LANG = lang
        ui = m.UI.__new__(m.UI)
        ui.s = FakeScr(); ui.rows = m.load(); ui.orph = fake; ui.mode = "orphans"
        ui.sel = 0; ui.top = 0; ui.query = ""; ui.searching = False
        ui.editing_days = False; ui.daybuf = ""; ui.msg = ""; ui.detail = None
        ui.pending_delete = ui.pending_kill = ui.pending_rm = None
        ui.pending_purge = None
        ui.picked = set(); ui.grouped = False; ui.collapsed = set()
        drawn = {}
        ui.put = lambda y, x, txt, a=0: drawn.__setitem__(y, drawn.get(y, "") + txt)
        ui.draw()
        body = height - m.CHROME_ROWS
        for y, line in sorted(drawn.items()):
            if not 2 <= y <= 1 + min(len(fake), body):
                continue
            for kind, key in keys.items():
                lbl = m.t(key)
                i = line.find(lbl)
                if i < 0:
                    continue
                seen.add((lang, kind))
                if line[i + len(lbl):i + len(lbl) + 1] != " ":
                    bad.append(f"{lang}/{kind}:{line[i:i + len(lbl) + 8]!r}")
                break
    m.LANG = "zh"
    if bad:
        return FAIL, "類型欄黏連 " + "、".join(bad[:3])
    if len(seen) != 9:
        return FAIL, f"斷言空轉：三語 × 三種列只畫到 {len(seen)}/9"
    return PASS, "zh / en / ja × 程序 / job / project 九種組合皆有分隔"


@check("P 清 project 的兩段確認", "最危險的動作可能一按就執行")
def t_purge_gate():
    """按一次 P 只能跳確認、不能刪東西；按第二次才動手；有 session 在跑就拒絕。

    這是全工具最危險的動作（連同整個 project 的對話一起刪），所以把「第一次按下去
    什麼都沒發生」這件事寫成斷言，而不是靠讀程式碼確認。

    三個破壞性函式全部換成記錄器，所以這道檢查不會碰到任何真實資料。
    """
    m = load_tool()
    rows = m.load()
    if not rows:
        return SKIP, "本機無 session"

    base = rows[0]
    grp = "/tmp/purge-gate-probe"
    fake = []
    for i in range(3):
        r = dict(base); r["cwd"] = grp; r["pid"] = 0
        r["uuid"] = f"{i:08d}-0000-0000-0000-000000000000"
        fake.append(r)

    class FakeScr:
        def getmaxyx(self): return (44, 118)
        def erase(self): pass
        def refresh(self): pass

    def build(rows_):
        ui = m.UI.__new__(m.UI)
        ui.s = FakeScr(); ui.rows = rows_; ui.orph = []; ui.mode = "sessions"
        ui.top = 0; ui.query = ""; ui.searching = False; ui.editing_days = False
        ui.daybuf = ""; ui.msg = ""; ui.detail = None
        ui.pending_delete = ui.pending_kill = ui.pending_rm = None
        ui.pending_purge = None; ui.picked = set()
        ui.grouped = True; ui.collapsed = set()
        ui.refresh_data = lambda: None
        d = ui.display()
        ui.sel = next((i for i, e in enumerate(d)
                       if e[0] == "header" and e[1] == grp), -1)
        return ui

    calls = []
    orig = (m.delete_many, m.purge_project, m.trash_dir, m.purge_plan)
    m.trash_dir = lambda: pathlib.Path("/tmp/purge-gate-probe-trash")
    m.delete_many = lambda rs, others=None, dest=None: (
        calls.append(("delete", len(rs))), (len(rs), 0, 0, [], []))[1]
    m.purge_project = lambda item, dest: (calls.append(("purge", item["cwd"])), (True, "ok"))[1]
    m.purge_plan = lambda cwd: ["(plan)"]
    try:
        ui = build(fake)
        if ui.sel < 0:
            return FAIL, "合成的群組沒有出現在分組檢視裡"
        ui.act_purge_group()                       # 第一次
        if calls:
            return FAIL, f"第一次按 P 就動手了：{calls}"
        if not ui.detail or not ui.pending_purge:
            return FAIL, "第一次按 P 沒有跳出確認畫面"
        body = "\n".join(ui.detail)
        missing = [r["uuid"][:8] for r in fake if m.display_name(r) not in body]
        if len(missing) == len(fake):
            return FAIL, "確認畫面沒有列出任何 session 名稱（只顯示數量曾害人刪錯）"

        ui.act_purge_group()                       # 第二次
        kinds = [c[0] for c in calls]
        if kinds != ["delete", "purge"]:
            return FAIL, f"第二次按 P 的動作順序不對：{kinds}"
        if ui.pending_purge is not None:
            return FAIL, "執行後沒有清掉 pending 狀態"

        calls.clear()                              # 有 session 在跑就該拒絕
        live = [dict(r) for r in fake]
        live[1]["pid"] = 99999
        ui2 = build(live)
        ui2.act_purge_group()
        if calls or ui2.detail:
            return FAIL, "有 session 執行中卻沒有擋下來"
    finally:
        m.delete_many, m.purge_project, m.trash_dir, m.purge_plan = orig
    return PASS, "一按只確認、二按才執行、執行中則拒絕"


@check("i 詳細面板（殘留三型＋分組 project × 三語）", "按 i 沒反應或標籤被截斷")
def t_detail_orphan():
    """殘留三型與分組檢視的群組標題列，在三語下都要產得出面板、標籤不被截掉。

    標籤是 `fit(label, 12)` 排出來的，日文標籤最長——某個新標籤超過 12 欄時
    會被截成「親プロセ…」，而中英文永遠看不到。
    """
    m = load_tool()
    fake = [{"type": "proc", "pid": 4242, "ppid": 1, "tty": "", "cmd": "claude --x", "why": "w"},
            {"type": "job", "job": "3cb79623", "state": "done", "detail": "", "sessionId": "s",
             "createdAt": "2026-08-17T10:11:12Z", "size": 1, "worktree": "", "intent": "i",
             "path": "/tmp/j", "why": "w"},
            {"type": "project", "dir": "/tmp/p", "cwd": "/tmp/c", "mem": True,
             "size": 0, "why": "w"}]

    class FakeScr:
        def getmaxyx(self): return (40, 120)
        def erase(self): pass
        def refresh(self): pass

    rows = m.load()
    orig, bad, made = m.purge_plan, [], 0
    m.purge_plan = lambda cwd: ["(plan)"]

    def probe(tag, setup):
        """建 UI、按 i、檢查面板。回傳是否算一次有效產出。"""
        nonlocal made
        ui = m.UI.__new__(m.UI)
        ui.s = FakeScr(); ui.rows = rows; ui.orph = fake; ui.mode = "orphans"
        ui.sel = 0; ui.top = 0; ui.query = ""; ui.searching = False
        ui.editing_days = False; ui.daybuf = ""; ui.msg = ""; ui.detail = None
        ui.pending_delete = ui.pending_kill = ui.pending_rm = None
        ui.pending_purge = None; ui.picked = set()
        ui.grouped = False; ui.collapsed = set()
        setup(ui)
        ui.act_detail()
        if not ui.detail:
            bad.append(f"{tag}:空面板")
            return
        made += 1
        for line in ui.detail:
            if "…" in line[:12]:
                bad.append(f"{tag}:{line[:12]!r}")
                return

    try:
        for lang in ("zh", "en", "ja"):
            m.LANG = lang
            for i, it in enumerate(fake):
                probe(f"{lang}/{it['type']}", lambda ui, i=i: setattr(ui, "sel", i))
            if rows:                              # 分組檢視的群組標題列
                def on_header(ui):
                    ui.mode = "sessions"; ui.grouped = True
                    ui.sel = next((k for k, e in enumerate(ui.display())
                                   if e[0] == "header"), 0)
                probe(f"{lang}/group", on_header)
    finally:
        m.purge_plan = orig
        m.LANG = "zh"
    if bad:
        return FAIL, "、".join(bad[:3])
    want = 9 + (3 if rows else 0)
    if made != want:
        return FAIL, f"斷言空轉：只產出 {made}/{want} 個面板"
    return PASS, f"{want} 種組合皆有面板、標籤未被截斷"


@check("--restore 不接受會跑出回收桶的名稱", "還原會把家目錄的檔案搬進 ~/.claude")
def t_restore_contained():
    """`--restore` 的參數必須是回收桶裡的目錄名，不能是路徑。

    `TRASH / name` 在 name 為絕對路徑時，pathlib 會把整段取代掉——
    `Path("/a/b") / "/Users/x"` 就是 `/Users/x`。那之後的還原迴圈會拿家目錄
    當來源，把使用者的檔案一個個搬進 ~/.claude。這件事真的發生過，所以
    這道檢查驗的是「守衛在動手之前就擋下來」。
    """
    m = load_tool()
    bad = []
    for name in ("/tmp", "..", "../..", "a/b", ""):
        try:
            m.cli_restore(name)
        except SystemExit:
            continue                       # 正確：擋下並離開
        except Exception as e:
            bad.append(f"{name!r}→{type(e).__name__}")
            continue
        bad.append(f"{name!r}→沒擋")
    if bad:
        return FAIL, "、".join(bad)
    return PASS, "絕對路徑、.. 與含分隔符的名稱都被擋下"


@check("P 會備份官方計畫列出的每一個目錄", "巢狀 project 會被無備份地刪掉")
def t_purge_backs_up_plan():
    """`claude project purge <路徑>` 對路徑是**遞迴**的：給它家目錄，
    底下每一個 project 都會被刪。所以備份必須以官方計畫為準，
    不能只備份自己算得出來的那一個目錄。

    這正是實際出事的形狀——使用者對家目錄按 P，26 個 session 的 project
    被官方指令刪掉，而回收桶裡只有一個目錄。計畫早就列出來了，程式沒讀。
    """
    m = load_tool()
    tmp = pathlib.Path(tempfile.mkdtemp())
    keep = (m.CLAUDE, m.HIST, m.purge_plan, m.subprocess)
    try:
        for name in ("A", "B", "C"):
            d = tmp / "projects" / name
            d.mkdir(parents=True)
            (d / f"{name}.jsonl").write_text("{}", encoding="utf-8")
        m.CLAUDE = tmp
        m.HIST = tmp / "history.jsonl"
        m.HIST.write_text("", encoding="utf-8")
        plan = [f"  dir:    {tmp/'projects'/n}" for n in ("A", "B", "C")]

        calls = []

        class FakeProc:
            returncode, stdout, stderr = 0, "", ""

        class FakeSub:
            @staticmethod
            def run(cmd, **kw):
                calls.append(cmd)
                return FakeProc()

        # 1) 計畫列三個目錄 → 三個都要進回收桶
        m.purge_plan = lambda cwd: plan
        m.subprocess = FakeSub
        dest = tmp / "trash"; dest.mkdir()
        ok, msg = m.purge_project({"cwd": "/x", "dir": str(tmp/"projects"/"A")}, dest)
        if not ok:
            return FAIL, f"purge_project 失敗：{msg}"
        missing = [n for n in ("A", "B", "C")
                   if not (dest / "projects" / n / f"{n}.jsonl").exists()]
        if missing:
            return FAIL, f"計畫列了 A/B/C，回收桶卻沒有 {'/'.join(missing)}"
        if not calls:
            return FAIL, "沒有真的呼叫 claude project purge"

        # 2) 讀不到計畫 → 中止，且不得呼叫 purge
        calls.clear()
        m.purge_plan = lambda cwd: []
        dest2 = tmp / "trash2"; dest2.mkdir()
        ok2, msg2 = m.purge_project({"cwd": "/x", "dir": str(tmp/"projects"/"A")}, dest2)
        if ok2 or calls:
            return FAIL, "計畫讀不到時仍然動手了"
    finally:
        m.CLAUDE, m.HIST, m.purge_plan, m.subprocess = keep
        shutil.rmtree(tmp, ignore_errors=True)
    return PASS, "三個目錄全部備份；讀不到計畫則中止"


@check("load() 能列出 session 且名稱非空", "清單顯示異常")
def t_load():
    m = load_tool()
    rows = m.load()
    if not rows:
        return SKIP, "本機無 session"
    # 「單一 session 沒有名稱」不代表欄位改了：
    #   · 全新 session 還沒被 Claude Code 產生標題
    #   · 完全由 cross-session message 驅動的 bridge session，其 user 訊息被標成
    #     isMeta，所以 first 抓不到——這是正確行為，而且是遠端協作的常態
    # 真正代表「欄位改了」的訊號是：**一條都取不到名稱**。
    named = [r for r in rows if r["custom"] or r["ai"] or r["first"]]
    if not named:
        return FAIL, f"{len(rows)} 條全部取不到名稱（aiTitle / customTitle / lastPrompt 可能改名）"
    return PASS, (f"{len(rows)} 條，{len(named)} 條有名稱"
                  + (f"（{len(rows)-len(named)} 條無名：新 session 或無真人 prompt 的 bridge session）"
                     if len(named) < len(rows) else ""))


# ─────────────────────── 動態（--live）───────────────────────
def live_checks():
    print("\n動態檢查（會派一個拋棄式背景任務，結束後自動清除）")
    m = load_tool()

    r = claude("--bg", "只回答 ok，不要做其他事", timeout=90)
    mm = re.search(r"backgrounded · ([0-9a-f]{8})", r.stdout or "")
    if not mm:
        results.append((FAIL, "claude --bg 可派發背景任務", (r.stdout or r.stderr)[:70], "背景相關功能全失效"))
        print(f"  ✗ {'claude --bg 可派發背景任務':<44}{(r.stdout or r.stderr)[:70]}")
        return
    job = mm.group(1)
    print(f"  ✓ {'claude --bg 可派發背景任務':<44}job {job}")
    results.append((PASS, "claude --bg 可派發背景任務", f"job {job}", ""))
    time.sleep(8)

    @check("jobs/<id>/state.json 結構未變", "job 偵測、R 鍵失效")
    def t_state():
        f = CLAUDE / "jobs" / job / "state.json"
        if not f.exists():
            return FAIL, "state.json 不存在"
        d = json.loads(f.read_text(encoding="utf-8"))
        miss = {"sessionId", "daemonShort", "state"} - set(d)
        if miss:
            return FAIL, f"缺 {sorted(miss)}"
        if d["daemonShort"] != d["sessionId"][:8]:
            return FAIL, f"daemonShort({d['daemonShort']}) ≠ sessionId 前 8 碼"
        return PASS, f"sessionId／daemonShort 對應正確，state={d['state']}"
    t_state()

    sid = json.loads((CLAUDE / "jobs" / job / "state.json").read_text())["sessionId"]

    @check("claude stop 結束程序但保留 job", "K 的行為假設不成立")
    def t_stop():
        claude("stop", job, timeout=40)
        time.sleep(3)
        job_alive = (CLAUDE / "jobs" / job).is_dir()
        data = json.loads(claude("agents", "--json", "--all").stdout or "[]")
        entry = [a for a in data if a.get("id") == job]
        has_pid = bool(entry) and "pid" in entry[0]
        if not job_alive:
            return FAIL, "job 被 stop 刪掉了（行為已改變）"
        if has_pid:
            return FAIL, "stop 之後仍有 pid"
        return PASS, "job 保留、pid 消失，與假設一致"
    t_stop()

    @check("claude rm 刪 job 但保留對話", "R 鍵可能誤刪對話")
    def t_rm():
        claude("rm", job, timeout=40)
        time.sleep(2)
        job_gone = not (CLAUDE / "jobs" / job).is_dir()
        tr = [p for p in PROJECTS.glob(f"*/{sid}.jsonl")]
        if not job_gone:
            return FAIL, "job 未被刪除"
        if not tr:
            return FAIL, "**對話被一併刪除**（嚴重行為變更）"
        return PASS, "job 已刪、對話完好"
    t_rm()

    # 清乾淨
    rows = [r for r in m.load() if r["uuid"] == sid]
    if rows:
        ok, removed, hh, _, _ = m.delete_many(rows, m.load())
        print(f"  · 清理：刪除測試 session（{removed} 個路徑、history {hh} 行）")


def claude_version():
    """只取版號本身，例如 '2.1.234'。"""
    out = (claude("--version").stdout or "").strip()
    m = re.search(r"\d+\.\d+\.\d+", out)
    return m.group(0) if m else (out or "unknown")


def prior_runs():
    if not HISTORY.exists():
        return []
    out = []
    for line in HISTORY.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def compare(prev, ver, states):
    """跟上一次「不同版本」的紀錄比對，指出哪些檢查換了狀態。"""
    ref = next((r for r in reversed(prev) if r.get("version") != ver), None)
    if not ref:
        return
    print(f"\n與 {ref['version']}（{ref['when'][:10]}）比對：")
    old = ref.get("checks", {})
    changed = [(k, old.get(k, "—"), v) for k, v in states.items() if old.get(k, v) != v]
    gone = [k for k in old if k not in states]
    if not changed and not gone:
        print("  無差異——所有檢查結果與該版本一致")
    for k, o, n in changed:
        flag = "⚠" if n == FAIL else "·"
        print(f"  {flag} {k}：{o} → {n}")
    for k in gone:
        print(f"  · {k}：該版有、本次未執行（可能是 --live 沒開）")


def main():
    global VERBOSE
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="加做動態檢查（會花少量額度）")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--no-record", action="store_true", help="不要寫入 test-compat-history.jsonl")
    ap.add_argument("--history", action="store_true", help="只列出歷次執行紀錄後結束")
    a = ap.parse_args()
    VERBOSE = a.verbose

    if a.history:
        rows = prior_runs()
        if not rows:
            print("尚無紀錄"); return 0
        print(f"{'版本':<12}{'日期':<12}{'模式':<8}{'通過':>5}{'失敗':>5}{'略過':>5}")
        for r in rows:
            print(f"{r['version']:<12}{r['when'][:10]:<12}{'live' if r.get('live') else 'static':<8}"
                  f"{r['pass']:>5}{r['fail']:>5}{r['skip']:>5}")
        return 0

    ver = claude_version()
    print(f"Claude Code {ver}")
    print(f"設定目錄 {CLAUDE}")
    last = prior_runs()
    if last:
        r = last[-1]
        same = "（同版本）" if r["version"] == ver else f"（**版本已從 {r['version']} 變更**）"
        print(f"上次執行 {r['version']} {r['when'][:16]}：通過 {r['pass']} 失敗 {r['fail']} {same}")
    print()
    print("靜態檢查（唯讀，不花額度）")
    for fn in (t_projects, t_jsonl, t_fields, t_history, t_sidedirs, t_settings,
               t_days_min, t_agents_json, t_agents_id, t_subcommands, t_nsp,
               t_flags, t_purge, t_tool, t_undefined, t_widths, t_widths_tui, t_widths_group, t_widths_orphan, t_detail_orphan, t_purge_gate, t_purge_backs_up_plan, t_restore_contained, t_load):
        fn()

    if a.live:
        live_checks()

    n_pass = sum(1 for s, *_ in results if s == PASS)
    n_fail = sum(1 for s, *_ in results if s == FAIL)
    n_skip = sum(1 for s, *_ in results if s == SKIP)
    states = {name: st for st, name, *_ in results}
    print(f"\nClaude Code {ver}　通過 {n_pass}　失敗 {n_fail}　略過 {n_skip}")

    compare(last, ver, states)

    if not a.no_record:
        rec = {"when": time.strftime("%Y-%m-%dT%H:%M:%S"), "version": ver,
               "live": bool(a.live), "pass": n_pass, "fail": n_fail, "skip": n_skip,
               "checks": states}
        with HISTORY.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(f"已記錄至 {HISTORY.name}")
    if n_fail:
        print("\n失敗項目與影響：")
        for s, name, detail, why in results:
            if s == FAIL:
                print(f"  ✗ {name}\n      {detail}" + (f"\n      影響：{why}" if why else ""))
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
