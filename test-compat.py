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


def drive_keys(m, rows, keys, setup=None):
    """用腳本化的按鍵真的跑一次 UI.run()，回傳跑完的 ui。

    直接呼叫 act_* 方法測不到按鍵繫結與模式切換——那正是使用者實際碰到的那一層。
    """
    class Scr:
        def __init__(self): self.keys = list(keys)
        def getmaxyx(self): return (16, 100)
        def erase(self): pass
        def refresh(self): pass
        def keypad(self, *a): pass
        def bkgd(self, *a): pass
        def addstr(self, *a): pass
        def clear(self): pass
        def get_wch(self):
            if not self.keys:
                raise SystemExit
            return self.keys.pop(0)

    saved = (m.curses.curs_set, m.init_theme, m.cp)
    m.curses.curs_set = lambda *a: None
    m.init_theme = lambda: None
    m.cp = lambda pid: 0
    try:
        ui = m.UI.__new__(m.UI)
        ui.s = Scr(); ui.rows = rows; ui.orph = []; ui.trash = []
        ui.reset_state(); ui.grouped = False
        ui.sel = next((i for i, e in enumerate(ui.display()) if e[0] == "session"), 0)
        if setup:
            setup(ui)
        try:
            ui.run()
        except SystemExit:
            pass
        return ui
    finally:
        m.curses.curs_set, m.init_theme, m.cp = saved


def detail_text(ui):
    """把資訊面板的內容取成純文字。面板的列是 (文字, 路徑)，這裡只要文字。"""
    d = ui.detail or {}
    return [x for x, _ in d.get("rows", [])]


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


@check("t() 用到的字串鍵都存在", "介面在某條路徑上會 KeyError 崩潰")
def t_str_keys():
    """全檔掃 `t("key")`，每個鍵都必須在 STR 裡。

    未定義名稱那道檢查抓不到這種——鍵是字串不是名稱。移除功能時順手刪掉
    「看起來沒人用」的字串，結果有兩個還被別的面板用著，就是這樣冒出來的。
    """
    m = load_tool()
    src = (HERE / "claude-sessions.py").read_text(encoding="utf-8")
    used = set(re.findall(r'\bt\(\s*["\']([a-z_0-9]+)["\']', src))
    missing = sorted(used - set(m.STR))
    if missing:
        return FAIL, "STR 缺少：" + "、".join(missing)
    return PASS, f"{len(used)} 個鍵全部存在（STR 共 {len(m.STR)} 個）"


@check("標籤在三語都放得下欄寬（全檔靜態掃描）", "某個標籤在某語言被截成「最初の prom…」")
def t_label_widths():
    """全檔掃 `fit(t("key"), N)` / `rfit(...)`，斷言三語的顯示寬度都 ≤ N。

    比「逐個面板建 UI 去驗」可靠：面板每多一個就要記得補一種情境，
    而「忘了補」本身不會有人喊。靜態掃描則是**新增標籤自動納入**。
    這道檢查是外部驗收者提的，因為前一版的面板斷言剛好漏掉標籤最長的那個面板。
    """
    m = load_tool()
    src = (HERE / "claude-sessions.py").read_text(encoding="utf-8")
    hits = re.findall(r"\br?fit\(\s*t\(\s*[\"']([a-z_0-9]+)[\"']\s*\)\s*,\s*([A-Za-z_0-9]+)\s*\)", src)
    if not hits:
        return FAIL, "掃不到任何 fit(t(...), N) —— 正規式與程式碼對不上了"
    bad = []
    for key, width in hits:
        # 寬度可能是字面數字或模組常數。解析不到就**報出來**，不能靜默跳過——
        # 靜默跳過的話，把欄寬換成區域變數就能讓這道檢查悄悄失效。
        if width.isdigit():
            n = int(width)
        elif isinstance(getattr(m, width, None), int):
            n = getattr(m, width)
        else:
            bad.append(f"{key}: 欄寬 {width} 解析不到，請改用模組常數"); continue
        if key not in m.STR:
            bad.append(f"{key}: STR 沒有這個鍵"); continue
        for lang, text in zip(m.LANGS, m.STR[key]):
            w = m.dwidth(text)
            if w > n:
                bad.append(f"{key}/{lang} 寬{w}>{n}「{text}」")
    if bad:
        return FAIL, "、".join(bad[:4])
    return PASS, f"{len(set(k for k, _ in hits))} 個標籤 × 三語都放得下"


def _xterm_rgb(i):
    """xterm-256 索引 → RGB。前 16 色是慣用值，216 色立方 + 24 階灰是規格算得出來的。"""
    if i < 16:
        return [(0, 0, 0), (205, 0, 0), (0, 205, 0), (205, 205, 0), (0, 0, 238),
                (205, 0, 205), (0, 205, 205), (229, 229, 229), (127, 127, 127),
                (255, 0, 0), (0, 255, 0), (255, 255, 0), (92, 92, 255),
                (255, 0, 255), (0, 255, 255), (255, 255, 255)][i]
    if i < 232:
        i -= 16
        lv = [0, 95, 135, 175, 215, 255]
        return (lv[i // 36], lv[(i // 6) % 6], lv[i % 6])
    v = 8 + (i - 232) * 10
    return (v, v, v)


def _contrast(a, b):
    """WCAG 對比度。"""
    def lum(idx):
        def ch(c):
            c /= 255
            return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        r, g, bl = _xterm_rgb(idx)
        return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(bl)
    la, lb = lum(a), lum(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


@check("每個主題的對比都夠", "某個主題的文字在該底色上讀不到")
def t_theme_contrast():
    """逐主題算每組「前景／背景」的 WCAG 對比度。

    這道是使用者回報「Tab 換候選…那行太暗」之後補的：一量才發現 `dim` 不是那一處的
    問題，而是**八個主題有六個低於 3.0**，nord 只有 1.59——等於那個顏色到處都讀不到。
    肉眼在自己慣用的那個主題上看不出其他七個的問題，所以要用算的。

    門檻分兩級：**內文** 4.0（WCAG AA 對小字要求 4.5，終端機字型偏粗，取 4.0）、
    **狀態記號**（`●`／`▪`／`⚙` 這種單一字元）2.5——它們是符號不是文章，
    而且旁邊就有同義的文字欄位。
    """
    m = load_tool()
    # ("前景鍵", "背景鍵", 門檻)。游標列的前景可能是 sel_fg（淺色主題必須反白），
    # 沒指定就沿用 fg——這裡照 cp() 的實際邏輯取值，不能各寫一次。
    pairs = [("fg", "bg", 4.0), ("dim", "bg", 4.0), ("head", "bg", 4.0),
             ("sel_fg", "sel_bg", 4.0),
             ("bar_fg", "bar_bg", 3.0),           # 上下列是粗體大字，WCAG 大字門檻 3.0
             ("sel_bg", "bg", 2.0),               # 反光條要看得出來是一條
             ("run", "bg", 2.5), ("bgm", "bg", 2.5), ("job", "bg", 2.5)]
    # 狀態記號**不會**畫在游標列上（draw() 是 `if not attr` 才重新上色），
    # 所以沒有 run/sel_bg 這種配對——驗了反而是驗一個不存在的情境。

    bad, checked = [], 0
    for name in m.THEMES:
        th = m.theme_of(name)                     # 經過正規化，選填欄位已補齊
        if th is None:                            # default 不上色，沒有可算的顏色
            continue
        for a, b, floor in pairs:
            fga, bgb = th.get(a), th.get(b)
            if fga is None or bgb is None:
                bad.append(f"{name}: 缺少 {a} 或 {b}"); continue
            r = _contrast(fga, bgb)
            checked += 1
            if r < floor:
                bad.append(f"{name} {a}/{b}={r:.2f}<{floor}")
    if not checked:
        return FAIL, "一個主題都沒驗到——THEMES 的結構可能改了"
    if bad:
        return FAIL, "、".join(bad[:4]) + (f"…共 {len(bad)} 項" if len(bad) > 4 else "")
    return PASS, f"{len(m.THEMES) - 1} 個主題 × {len(pairs)} 組配對全部達標"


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
        ui.reset_state()
        ui.grouped = grouped                     # ← 這道檢查的重點，不能靠預設值
        ui.sel = 0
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
        ui.reset_state()
        ui.grouped = True                        # 這道專驗群組標題列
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
    """殘留檢視兩種列（程序／job）的類型欄後面必須有空白。

    這一欄踩過同一個坑：日文的「プロセス」顯示寬度剛好等於欄寬，`fit()` 填滿之後
    就跟 pid 黏在一起，而中英文因為字短永遠看不到。兩種列各自不同寬，
    所以驗的一樣是欄位邊界而非總寬。

    資料是合成的：本機不見得兩種殘留都有，靠現場資料會讓這道檢查時綠時空轉。
    """
    m = load_tool()
    fake = [{"type": "proc", "pid": 4242, "tty": "", "cmd": "claude", "why": "x"},
            {"type": "job", "job": "3cb79623", "state": "done", "size": 1, "why": "y"}]
    keys = {"proc": "k_proc", "job": "k_job"}
    height = len(fake) + m.CHROME_ROWS + 1

    class FakeScr:
        def getmaxyx(self): return (height, 120)
        def erase(self): pass
        def refresh(self): pass

    bad, seen = [], set()
    for lang in ("zh", "en", "ja"):
        m.LANG = lang
        ui = m.UI.__new__(m.UI)
        ui.s = FakeScr(); ui.rows = m.load(); ui.orph = fake
        ui.reset_state()
        ui.mode, ui.grouped, ui.sel = "orphans", False, 0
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
    if len(seen) != 6:
        return FAIL, f"斷言空轉：三語 × 兩種列只畫到 {len(seen)}/6"
    return PASS, "zh / en / ja × 程序 / job 六種組合皆有分隔"


@check("i 詳細面板三情境都產得出來", "某個情境按 i 沒反應")
def t_detail_orphan():
    """殘留兩型與分組檢視的群組標題列，在三語下都要產得出面板。

    只驗「有沒有東西」；標籤放不放得下欄寬由 t_label_widths() 靜態掃描負責——
    那道對全檔的 `fit(t(...), N)` 一次驗完，不必每加一個面板就補一種情境。
    """
    m = load_tool()
    fake = [{"type": "proc", "pid": 4242, "ppid": 1, "tty": "", "cmd": "claude --x", "why": "w"},
            {"type": "job", "job": "3cb79623", "state": "done", "detail": "", "sessionId": "s",
             "createdAt": "2026-08-17T10:11:12Z", "size": 1, "worktree": "", "intent": "i",
             "path": "/tmp/j", "why": "w"}]

    class FakeScr:
        def getmaxyx(self): return (40, 120)
        def erase(self): pass
        def refresh(self): pass

    rows = m.load()
    bad, made = [], 0

    def probe(tag, setup):
        """建 UI、按 i、檢查面板。回傳是否算一次有效產出。"""
        nonlocal made
        ui = m.UI.__new__(m.UI)
        ui.s = FakeScr(); ui.rows = rows; ui.orph = fake
        ui.reset_state()
        ui.mode, ui.grouped, ui.sel = "orphans", False, 0
        setup(ui)
        ui.act_detail()
        if not ui.detail:
            bad.append(f"{tag}:空面板")
            return
        made += 1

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
        m.LANG = "zh"
    if bad:
        return FAIL, "、".join(bad[:3])
    want = 6 + (3 if rows else 0)
    if made != want:
        return FAIL, f"斷言空轉：只產出 {made}/{want} 個面板"
    return PASS, f"{want} 種組合皆有面板"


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


@check("重新掃描後游標留在同一條 session", "接續一條 session 回來，游標會指到別條")
def t_sel_follows_identity():
    """清單按 mtime 排序，所以 `Enter` 接續一條回來之後那條會跳到最前面。

    游標若只記索引，就會停在原地、指到另一條——使用者看到的是「工具自己亂跳」，
    而且下一個動作（`d`、`K`）會作用在沒預期的對象上。這裡驗的是**身分**被記住。
    """
    m = load_tool()
    rows = m.load()
    if len(rows) < 3:
        return SKIP, "session 太少，排序變動測不出來"

    class FakeScr:
        def getmaxyx(self): return (40, 120)
        def erase(self): pass
        def refresh(self): pass

    def build(grouped):
        ui = m.UI.__new__(m.UI)
        ui.s = FakeScr(); ui.rows = [dict(r) for r in rows]; ui.orph = []
        ui.reset_state()
        ui.grouped = grouped                     # ← build() 的參數，不能靠預設值
        return ui

    bad = []
    for grouped in (False, True):
        ui = build(grouped)
        d = ui.display()
        # 挑一條「不是第一列」的 session 當游標所在
        idx = next((i for i, e in enumerate(d) if e[0] == "session" and i > 1), None)
        if idx is None:
            continue
        ui.sel = idx
        target = d[idx][1]["uuid"]

        # 模擬接續回來：那條的 mtime 變成最新，整份重排
        bumped = [dict(r) for r in ui.rows]
        newest = max(r["mtime"] for r in bumped) + 60
        for r in bumped:
            if r["uuid"] == target:
                r["mtime"] = newest
        bumped.sort(key=lambda r: r["mtime"], reverse=True)

        orig_load, orig_orph = m.load, m.orphans
        m.load = lambda *a, **k: bumped
        m.orphans = lambda: []
        try:
            ui.refresh_data()
        finally:
            m.load, m.orphans = orig_load, orig_orph

        d2 = ui.display()
        if not 0 <= ui.sel < len(d2):
            bad.append(f"{'grp' if grouped else 'flat'}:游標跑出範圍"); continue
        kind, obj, _ = d2[ui.sel]
        got = obj["uuid"] if kind == "session" else f"（{kind}）"
        if got != target:
            bad.append(f"{'grp' if grouped else 'flat'}:{target[:8]}→{got[:8]}")

    if not bad:
        return PASS, "平鋪與分組：排序變動後游標仍指著同一條"
    return FAIL, "、".join(bad)


@check("n 先問目錄，不直接開", "按 n 會在沒預期的目錄開 session")
def t_new_dir_prompt():
    """`n` 只開輸入列、不動手；預設值是游標指著的那個 project；Tab 會換候選；
    路徑不是目錄時拒絕並留在輸入列。

    `spawn` 換成記錄器，所以這道檢查不會真的開任何 session。
    """
    m = load_tool()
    rows = m.load()
    if not rows:
        return SKIP, "本機無 session"

    class FakeScr:
        def getmaxyx(self): return (30, 120)
        def erase(self): pass
        def refresh(self): pass

    spawned = []
    ui = m.UI.__new__(m.UI)
    ui.s = FakeScr(); ui.rows = rows; ui.orph = []
    ui.reset_state()
    ui.grouped = False
    ui.spawn = lambda cmd, cwd, what, extra=None: spawned.append((cmd, cwd, extra))

    d = ui.display()
    idx = next((i for i, e in enumerate(d) if e[0] == "session"
                and e[1].get("cwd") and pathlib.Path(e[1]["cwd"]).is_dir()), None)
    if idx is None:
        return SKIP, "沒有 cwd 還存在的 session"
    ui.sel = idx
    want = d[idx][1]["cwd"]

    ui.act_new(persist=True)
    if spawned:
        return FAIL, f"按 n 就直接開了：{spawned}"
    if not ui.inp or ui.inp["buf"] != want:
        return FAIL, f"預設值不是游標那條的 cwd：{ui.inp and ui.inp['buf']} ≠ {want}"

    if len(ui.inp["cands"]) > 1:                  # Tab 要真的換到別的候選
        before = ui.inp["buf"]
        ui.inp["i"] = (ui.inp["i"] + 1) % len(ui.inp["cands"])
        ui.inp["buf"] = ui.inp["cands"][ui.inp["i"]]
        if ui.inp["buf"] == before:
            return FAIL, "Tab 沒有換到不同的候選"

    if ui.inp["accept"]("/definitely/not/a/dir/xyz"):   # 不是目錄 → 不可放行
        return FAIL, "路徑不是目錄卻回報成功（輸入列會被關掉）"
    if spawned:
        return FAIL, "路徑不是目錄卻還是開了"

    if not ui.inp["accept"](want):                # 正常路徑 → 開在那裡
        return FAIL, "正常路徑卻沒放行"
    if len(spawned) != 1 or spawned[0][1] != want:
        return FAIL, f"沒有開在指定目錄：{spawned}"
    if spawned[0][2] is not None:
        return FAIL, "persist=True 卻帶了不留紀錄的環境變數"

    spawned.clear()                               # N 要帶 SKIP_PROMPT_HISTORY
    ui.act_new(persist=False)
    ui.inp["accept"](want)
    if not spawned or (spawned[0][2] or {}).get("CLAUDE_CODE_SKIP_PROMPT_HISTORY") != "1":
        return FAIL, f"N 沒有帶不留紀錄的環境變數：{spawned}"

    return PASS, "預設值正確、Tab 換候選、壞路徑不放行、N 仍不留紀錄"


@check("transcript 解析與匯出", "v 看不到對話、或 E 匯出的內容不對")
def t_transcript_view():
    """`v`／`E` 是全工具唯一碰 `message` 內部結構的地方，官方明說那會隨版本變。

    所以驗的是**降級行為**：認得的照顯示、認不得的變成 `〔? …〕`、壞行跳過、
    整個檔壞掉也不能拋例外。合成一份含所有已知區塊型別的 transcript 來驗，
    不靠本機剛好有什麼。
    """
    m = load_tool()
    tmp = pathlib.Path(tempfile.mkdtemp())
    tr = tmp / "fake.jsonl"
    tr.write_text("\n".join([
        json.dumps({"type": "user", "timestamp": "2026-08-19T00:00:00Z",
                    "message": {"content": "你好"}}, ensure_ascii=False),
        json.dumps({"type": "assistant", "timestamp": "2026-08-19T00:00:01Z",
                    "message": {"content": [{"type": "thinking", "thinking": ""},
                                            {"type": "text", "text": "回覆內容"},
                                            {"type": "tool_use", "name": "Bash",
                                             "input": {"command": "ls -la\n/tmp",
                                                       "description": "列目錄"}},
                                            {"type": "tool_use", "name": "NewTool",
                                             "input": {"__unparsedToolInput": "x",
                                                       "weird_key": "看得到我"}},
                                            {"type": "tool_use", "name": "NoInput"},
                                            {"type": "brand-new-block"}]}}, ensure_ascii=False),
        json.dumps({"type": "user", "timestamp": "2026-08-19T00:00:02Z",
                    "message": {"content": [{"type": "tool_result", "content": "out"}]}},
                   ensure_ascii=False),
        json.dumps({"type": "user", "isMeta": True,
                    "message": {"content": "系統注入"}}, ensure_ascii=False),
        "{ 這行是壞的",
        json.dumps({"type": "system", "subtype": "x"}),
    ]), encoding="utf-8")

    ents = m.transcript_entries(tr)
    roles = [r for r, _, _ in ents]
    if roles != ["user", "assistant", "tool", "meta"]:
        return FAIL, f"角色判定錯誤：{roles}（工具結果應標成 tool、isMeta 標成 meta）"

    kinds = [k for k, _ in ents[1][1]]
    if kinds != ["fold", "text", "fold", "fold", "fold", "fold"]:
        return FAIL, f"區塊分類錯誤：{kinds}"

    tool_line = ents[1][1][2][1]                  # tool_use 要帶出實際指令
    if "ls -la" not in tool_line:
        return FAIL, f"工具呼叫沒有顯示指令：{tool_line!r}"
    if "\n" in tool_line:
        return FAIL, "多行指令沒有壓成一行"
    if "看得到我" not in ents[1][1][3][1]:
        return FAIL, f"未知工具沒有退回第一個字串參數：{ents[1][1][3][1]!r}"
    if "__unparsed" in ents[1][1][3][1]:
        return FAIL, "把 __ 開頭的內部鍵也顯示出來了"
    if "NoInput" not in ents[1][1][4][1]:
        return FAIL, "沒有 input 的工具應該只顯示工具名"
    if "回覆內容" not in ents[1][1][1][1]:
        return FAIL, "assistant 的 text 區塊沒有被取出來"
    if "?" not in ents[1][1][5][1]:
        return FAIL, f"未知區塊沒有標成〔? …〕：{ents[1][1][5][1]}"

    if m.transcript_entries(tmp / "does-not-exist.jsonl") != []:
        return FAIL, "檔案不存在時應回空清單而不是拋例外"

    row = dict(m.load()[0] if m.load() else {}, uuid="0" * 36, path=tr,
               cwd="/tmp", mtime=0, custom="測試", ai=None, first=None, entry="cli")
    md = m.export_markdown(row, ents)
    for must in ("你好", "回覆內容", "系統注入"):
        if must not in md:
            return FAIL, f"匯出的 markdown 少了「{must}」"
    if "> " not in md:
        return FAIL, "摺疊的區塊沒有寫成引用行"
    shutil.rmtree(tmp, ignore_errors=True)
    return PASS, f"四種角色、四種區塊、壞行與缺檔都處理正確（匯出 {len(md)} 字）"


@check("README 宣稱的檢查數與實際相符", "文件寫的數字是錯的")
def t_readme_counts():
    """兩份 README 都寫著「靜態 N 項」，而那個 N 是手寫的。

    這個數字我連錯三次——每加一項檢查就要記得改兩個檔、四個地方，而漏改**不會有人喊**。
    現在讓它自己對：找不到那句話也算失敗，這樣重寫章節時會被迫回來看一眼。
    """
    import re as _re
    src = (HERE / "test-compat.py").read_text(encoding="utf-8")
    m = _re.search(r"for fn in \(([^)]*)\)", src, _re.S)
    if not m:
        return FAIL, "找不到靜態檢查的註冊清單——本檔結構改了"
    actual = len([x for x in m.group(1).split(",") if x.strip()])

    want = {"README.zh-TW.md": r"\*\*靜態 (\d+) 項\*\*",
            "README.md": r"\*\*(\d+) static checks\*\*"}
    bad = []
    for name, pat in want.items():
        f = HERE / name
        if not f.exists():
            continue                              # repo 之外的環境不強求
        hit = _re.search(pat, f.read_text(encoding="utf-8"))
        if not hit:
            bad.append(f"{name} 找不到宣稱句")
        elif int(hit.group(1)) != actual:
            bad.append(f"{name} 寫 {hit.group(1)}，實際 {actual}")
    if bad:
        return FAIL, "、".join(bad)
    return PASS, f"兩份 README 都寫 {actual} 項，與註冊清單一致"


@check("UI 字串沒有 markdown 語法", "終端機會原樣印出 ** 星號")
def t_no_markdown():
    """`**粗體**` 在終端機不會變粗，只會多出兩對星號。

    這條是實作回收桶檢視時發現的：確認訊息寫成「將**永久刪除**」，
    在畫面上就是字面的星號。文件寫慣了很容易漏進 UI 字串。
    """
    m = load_tool()
    bad = [f"{k}/{m.LANGS[i]}" for k, vals in m.STR.items()
           for i, v in enumerate(vals) if "**" in v or "`" in v]
    if bad:
        return FAIL, "、".join(bad[:5]) + (f"…共 {len(bad)} 個" if len(bad) > 5 else "")
    return PASS, f"{len(m.STR)} 個字串都沒有 ** 或反引號"


@check("回收桶檢視：列出、還原、永久刪除", "t 看不到回收桶或還原壞掉")
def t_trash_view():
    """整條流程在暫存目錄裡跑：列出兩批（一批有 manifest、一批沒有）、
    還原、永久刪除。**不碰使用者真實的回收桶**。

    還原是這個工具唯一「把東西寫回 ~/.claude」的動作，而它出過事
    （`--restore` 吃絕對路徑那次），所以連按兩次的閘門要驗。
    """
    m = load_tool()
    tmp = pathlib.Path(tempfile.mkdtemp())
    keep = (m.CLAUDE, m.TRASH, m.HIST, m.PROJECTS)
    try:
        m.CLAUDE, m.TRASH, m.HIST, m.PROJECTS = tmp, tmp / ".trash", tmp / "history.jsonl", tmp / "projects"
        m.HIST.write_text('{"sessionId":"keep","display":"保留"}\n', encoding="utf-8")
        b1 = m.TRASH / "20260818-222904"
        (b1 / "projects" / "-home-x").mkdir(parents=True)
        (b1 / "projects" / "-home-x" / "aaaa1111.jsonl").write_text("{}", encoding="utf-8")
        (b1 / "history-removed.jsonl").write_text(
            '{"sessionId":"aaaa1111","display":"被刪的"}\n', encoding="utf-8")
        (b1 / "manifest.json").write_text(json.dumps(
            {"when": "2026-08-18 22:29:04", "history_lines": 1,
             "sessions": [{"uuid": "aaaa1111-2222-3333-4444-555566667777",
                           "name": "測試", "cwd": "/home/x"}]}, ensure_ascii=False),
            encoding="utf-8")
        b2 = m.TRASH / "20260818-221452"
        b2.mkdir(parents=True)
        (b2 / "stray.jsonl").write_text("{}", encoding="utf-8")   # 沒有 manifest 的舊批次

        batches = m.scan_trash()
        if len(batches) != 2:
            return FAIL, f"掃到 {len(batches)} 批，應該是 2"
        if batches[0]["name"] != "20260818-222904":
            return FAIL, "沒有把最新的排在前面"
        if batches[1]["manifest"]:
            return FAIL, "沒有 manifest 的批次被誤判成有"

        class FakeScr:
            def getmaxyx(self): return (24, 120)
            def erase(self): pass
            def refresh(self): pass

        ui = m.UI.__new__(m.UI)
        ui.s = FakeScr(); ui.rows = []; ui.orph = []; ui.trash = batches
        ui.reset_state()
        ui.mode, ui.sel = "trash", 0
        ui.refresh_data = lambda: None

        ui.act_detail()                            # i 要看得到 manifest 內容
        if not ui.detail or not any("測試" in l for l in detail_text(ui)):
            return FAIL, "i 面板沒有列出 manifest 裡的 session"

        ui.act_restore()                           # 第一次只確認
        if (tmp / "projects" / "-home-x" / "aaaa1111.jsonl").exists():
            return FAIL, "第一次按 Enter 就還原了"
        if not ui.pending_restore:
            return FAIL, "第一次按 Enter 沒有進入確認狀態"

        ui.act_restore()                           # 第二次才動手
        if not (tmp / "projects" / "-home-x" / "aaaa1111.jsonl").exists():
            return FAIL, "第二次按 Enter 沒有把 transcript 還原"
        if "被刪的" not in m.HIST.read_text(encoding="utf-8"):
            return FAIL, "history 行沒有併回去"

        ui.trash = m.scan_trash()
        ui.sel = next(i for i, b in enumerate(ui.trash) if b["name"] == "20260818-221452")
        ui.act_trash_rm()                          # 永久刪除也要兩段
        if not b2.exists():
            return FAIL, "第一次按 d 就永久刪掉了"
        ui.act_trash_rm()
        if b2.exists():
            return FAIL, "第二次按 d 沒有刪掉"
    finally:
        m.CLAUDE, m.TRASH, m.HIST, m.PROJECTS = keep
        shutil.rmtree(tmp, ignore_errors=True)
    return PASS, "列出兩批、i 看得到內容、Enter×2 還原、d×2 永久刪除"


@check("plan 檔的兩種副檔名都涵蓋", "刪除會留下 .workshop.md 孤兒")
def t_plan_files():
    """一個 slug 對應兩個檔：`<slug>.md` 與 `<slug>.workshop.md`。

    這是查 binary 才發現的（產生函式 `KOr(e){return[`${e}.md`,`${e}.workshop.md`]}`），
    先前只刪前者。順便驗「slug 被別的 session 共用時一個都不刪」——
    fork / branch 會複製 slug，誤刪會拿掉別人還在用的計畫。
    """
    m = load_tool()
    tmp = pathlib.Path(tempfile.mkdtemp())
    keep = m.plan_dir
    try:
        m.plan_dir = lambda cwd: tmp
        for name in ("abc.md", "abc.workshop.md", "other.md"):
            (tmp / name).write_text("x", encoding="utf-8")
        me = {"uuid": "u1", "slug": "abc", "cwd": "/x"}
        got = {f.name for f in m.plan_files(me, [me])}
        if got != {"abc.md", "abc.workshop.md"}:
            return FAIL, f"該刪的檔案不齊：{sorted(got)}"

        shared = [me, {"uuid": "u2", "slug": "abc", "cwd": "/y"}]
        if m.plan_files(me, shared):
            return FAIL, "slug 被別的 session 共用時仍然要刪"

        if m.plan_files({"uuid": "u3", "slug": None, "cwd": "/x"}, []):
            return FAIL, "沒有 slug 卻回傳了檔案"

        # 批次刪掉共用同一 slug 的兩條時，兩邊不能互相把對方算成「還在用」——
        # 否則兩個擁有者都沒了，plan 檔卻留成孤兒。
        a = {"uuid": "u1", "slug": "abc", "cwd": "/x", "pid": 0, "path": tmp / "a.jsonl",
             "proj": tmp, "size": 0, "msgs": 0, "mtime": 0, "custom": "a", "ai": None,
             "first": None, "entry": "cli", "kind": "cli", "job": None}
        b = dict(a, uuid="u2", custom="b", path=tmp / "b.jsonl")
        (tmp / "a.jsonl").write_text("{}", encoding="utf-8")
        (tmp / "b.jsonl").write_text("{}", encoding="utf-8")
        dest = tmp / "trash"; dest.mkdir()
        m.delete_many([a, b], [a, b], dest)
        left = sorted(f.name for f in tmp.glob("abc*"))
        if left:
            return FAIL, f"兩條共用 slug 的都刪了，plan 卻留下：{left}"

        # 反過來：其中一條還在跑（會被略過）→ plan 必須留著
        for name in ("abc.md", "abc.workshop.md"):
            (tmp / name).write_text("x", encoding="utf-8")
        (tmp / "a.jsonl").write_text("{}", encoding="utf-8")
        alive = dict(b, pid=4242)
        dest2 = tmp / "trash2"; dest2.mkdir()
        m.delete_many([a, alive], [a, alive], dest2)
        if not (tmp / "abc.md").exists():
            return FAIL, "還有執行中的 session 共用該 slug，plan 卻被刪了"
        # i 面板要看得到 plan 檔，而且截斷時要說「還有幾個」——
        # side dirs 齊全時 plan 會落到第 12 位之後，靜靜截掉等於騙人。
        rows = m.load()
        if rows:
            for name in ("abc.md", "abc.workshop.md"):
                (tmp / name).write_text("x", encoding="utf-8")

            class FakeScr:                     # 螢幕故意矮，長清單才會真的需要捲動
                def getmaxyx(self): return (14, 120)
                def erase(self): pass
                def refresh(self): pass

            r = dict(rows[0], slug="abc")
            ui = m.UI.__new__(m.UI)
            ui.s = FakeScr(); ui.rows = [r]; ui.orph = []
            ui.reset_state(); ui.grouped = False; ui.sel = 0
            ui.act_detail()
            body = "\n".join(detail_text(ui))
            if "abc.workshop.md" not in body:
                return FAIL, "i 面板沒有列出 plan 檔"

            # 面板改成可捲動之後，長清單不能再被丟掉——資料要全在，畫面才只顯示一部分
            long = [tmp / f"p{i}" for i in range(14)]
            orig_targets = m.delete_targets
            m.delete_targets = lambda s_, o_=None: long
            try:
                ui.detail = None
                ui.act_detail()
                body = "\n".join(detail_text(ui))
                shown = ui.detail_body()
            finally:
                m.delete_targets = orig_targets
            if "p13" not in body:
                return FAIL, "長清單被截掉了，捲動應該要能看到全部"
            if shown >= len(ui.detail["rows"]):
                return FAIL, f"可視列數 {shown} 沒有小於總列數，捲動測不到"

            # 游標要落在「可開啟」的列上，Enter 才有東西可開
            sel_path = ui.detail["rows"][ui.detail["sel"]][1]
            if sel_path is None:
                return FAIL, "游標沒有落在帶路徑的列上"

            # 開目錄與開文字檔各驗一次
            ui.view = None
            ui.open_path(tmp)
            if not ui.view or not any("abc.md" in x for _, x in ui.view["lines"]):
                return FAIL, "開啟目錄沒有列出內容"
            ui.view = None
            ui.open_path(tmp / "abc.md")
            if not ui.view or not any(l[1].strip() == "x" for l in ui.view["lines"]):
                return FAIL, "開啟文字檔沒有顯示內容"
            ui.view = None
            ui.open_path(tmp / "does-not-exist")
            if ui.view:
                return FAIL, "開啟不存在的路徑不該產生檢視"

            # 大檔要擋。不寫個真的大檔就走不到那道防護——測試檔案都很小，
            # 拿掉防護時檢查照樣綠，等於沒驗。
            big = tmp / "big.log"
            big.write_text("x" * 4_100_000, encoding="utf-8")
            ui.view = None
            ui.open_path(big)
            if ui.view:
                return FAIL, "超過 4 MB 的檔案不該直接讀進記憶體"
            big.unlink()
    finally:
        m.plan_dir = keep
        shutil.rmtree(tmp, ignore_errors=True)
    return PASS, ".md 與 .workshop.md 都涵蓋；共用 slug 時不刪；面板可捲動且開得了路徑"


@check("dwrap 正確且不是平方時間", "開啟長行檔案會把工具卡死")
def t_dwrap():
    """換行不能超過寬度，而且**不能是 O(n²)**。

    舊版對每個切點都重算一次前綴寬度，一行 4 MB 的 log 就把工具卡死——
    是加「開啟任意路徑」時用真實大檔測出來的，小檔案永遠測不到。
    """
    m = load_tool()
    cases = [("hello world foo bar", 11), ("中文字測試很長的一行內容", 8),
             ("abc", 10), ("", 10), ("a" * 25, 10), ("日本語 mixed 混在", 9)]
    for txt, w in cases:
        got = m.dwrap(txt, w)
        over = [l for l in got if m.dwidth(l) > w]
        if over:
            return FAIL, f"{txt[:16]!r} 切出超寬的列：{over[:2]}"
        if "".join(got).replace(" ", "") != txt.replace(" ", ""):
            return FAIL, f"{txt[:16]!r} 換行時掉字：{got}"

    import time as _t
    n = 200_000
    t0 = _t.time()
    rows = m.dwrap("x" * n, 100)
    dt = _t.time() - t0
    if len(rows) != n // 100:
        return FAIL, f"{n} 字切成 {len(rows)} 列，應該是 {n // 100}"
    if dt > 3.0:                                   # 平方版在這個長度要跑好幾分鐘
        return FAIL, f"{n} 字花了 {dt:.1f}s —— 看起來仍是平方時間"
    return PASS, f"{len(cases)} 種輸入不超寬不掉字；{n} 字 {dt:.2f}s"


@check("i 面板的游標永遠看得見且會卡在兩端", "按上之後反白消失，要按同樣次數的下才回得來")
def t_detail_cursor():
    """游標只落在「可開啟的路徑」列上，每次移動都看得見，兩端撞牆即停。

    使用者回報「在頂端按上，反光就不見了；按兩下上就要按兩下下才回到第一行」——
    原因不是沒夾範圍（四種檢視六種按鍵都夾得好好的），而是游標走到**不能做事的列**
    上時反白畫不出來。後來改成游標只在路徑列之間跳：停在資訊列本來就沒有意義。

    面板開場停在最上面（先讓人讀資訊），所以游標可能還在畫面外——
    但**只要按過一次 j/k 就必須看得見**，這才是使用者真正在意的性質。
    """
    m = load_tool()
    rows = m.load()
    if not rows:
        return SKIP, "本機無 session"

    class FakeScr:
        def getmaxyx(self): return (14, 100)
        def erase(self): pass
        def refresh(self): pass

    SEL = 1 << 20
    orig_cp = m.cp
    m.cp = lambda pid: SEL if pid == m.P_SEL else 0
    try:
        ui = m.UI.__new__(m.UI)
        ui.s = FakeScr(); ui.rows = rows; ui.orph = []; ui.trash = []
        ui.reset_state(); ui.grouped = False
        ui.sel = next(i for i, e in enumerate(ui.display()) if e[0] == "session")
        ui.act_detail()

        def highlighted():
            """回傳畫面上反白的那段文字；沒有就回 None。"""
            hits = []
            ui.put = lambda y, x, txt, a=0: hits.append((a & SEL, txt.strip()))
            ui.draw_overlay(ui.detail)
            return next((tx for a, tx in hits if a and tx), None)

        picks = ui.detail_picks()
        if len(picks) < 2:
            return SKIP, "這條 session 的可開啟路徑太少，測不出移動"

        for _ in range(40):                        # 一路往下，每按一次都要看得見
            ui.detail_move(1)
            if ui.detail["sel"] not in picks:
                return FAIL, f"游標停在不能做事的列上：{ui.detail['sel']}"
            if highlighted() is None:
                return FAIL, f"移動後 sel={ui.detail['sel']} 沒有可見的反白"
        bot = ui.detail["sel"]
        if bot != picks[-1]:
            return FAIL, f"往下撞牆應停在最後一個路徑 {picks[-1]}，實際 {bot}"
        ui.detail_move(1)
        if ui.detail["sel"] != bot:
            return FAIL, "底端還能再往下"
        ui.detail_move(-1)                         # 撞牆後按一次就要立刻回頭
        if ui.detail["sel"] == bot:
            return FAIL, "在底端按下再按上，游標沒有立刻移動（撞牆時多算了）"

        for _ in range(40):
            ui.detail_move(-1)
            if highlighted() is None:
                return FAIL, f"往上移動後 sel={ui.detail['sel']} 沒有可見的反白"
        if ui.detail["sel"] != picks[0]:
            return FAIL, f"往上撞牆應停在第一個路徑 {picks[0]}，實際 {ui.detail['sel']}"
        ui.detail_move(1)
        if ui.detail["sel"] == picks[0]:
            return FAIL, "在頂端按上再按下，游標沒有立刻移動"

        before = ui.detail["sel"]                   # PgUp/PgDn 只捲畫面，不動游標
        ui.detail_scroll(-99)
        if ui.detail["top"] != 0 or ui.detail["sel"] != before:
            return FAIL, "PgUp 應該只捲畫面、不動游標"

        # 從面板開檔案、看完關掉，要回到原來的面板而不是掉回 session 清單。
        # 這段走真正的按鍵迴圈——手動呼叫 act_* 測不到繫結那一層。
        u2 = drive_keys(m, rows, ["i", "j", "\n"])
        if not u2.view:
            return FAIL, "i → j → Enter 沒有開起檢視"
        u3 = drive_keys(m, rows, ["i", "j", "\n", "q"])
        if u3.view:
            return FAIL, "檢視裡按 q 沒有關掉"
        if not u3.detail:
            return FAIL, "看完檔案按 q 之後掉回清單，沒有回到原來的資訊面板"
        u4 = drive_keys(m, rows, ["v", "q"])       # 從清單直接看對話則不該冒出面板
        if u4.detail:
            return FAIL, "從清單按 v 看完，不該跑出資訊面板"
    finally:
        m.cp = orig_cp
    return PASS, "游標只落在路徑列、移動必可見、兩端撞牆即停、PgUp 不動游標、看完檔案回得到面板"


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
               t_flags, t_purge, t_tool, t_undefined, t_str_keys, t_label_widths, t_theme_contrast, t_widths, t_widths_tui, t_widths_group, t_widths_orphan, t_detail_orphan, t_restore_contained, t_sel_follows_identity, t_new_dir_prompt, t_transcript_view, t_readme_counts, t_no_markdown, t_trash_view, t_plan_files, t_dwrap, t_detail_cursor, t_load):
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
