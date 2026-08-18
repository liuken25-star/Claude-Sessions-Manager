#!/usr/bin/env python3
"""claude-sessions —— Claude Code session 的 TUI 管理工具（純 stdlib，無外部相依）。

整合原本三支腳本：
    list-sessions.py        跨 project 列出所有 session
    find-orphan-claude.sh   找出 SSH 斷線殘留的程序
    delete-session.py       刪除單一 session 的完整 on-disk 足跡

用法:
    ./claude-sessions.py            進入 TUI
    ./claude-sessions.py --list     非互動列出（可管線處理）
    ./claude-sessions.py --orphans  只列殘留程序
    ./claude-sessions.py --json     輸出 JSON

狀態欄（三格，彼此獨立）:
    ●  執行中（claude agents 裡有 pid）
    ▪  背景 session（sessionKind = bg）
    ⚙  有 job（~/.claude/jobs/<id>/），按 R 可清除

TUI 按鍵:
    j/k ↑/↓  移動      g/G  首/末      PgUp/PgDn  翻頁
    /        搜尋      Esc  清除搜尋
    Enter    詳細資料  y    複製 UUID 到剪貼簿（OSC 52，SSH 也有效）
    d        刪除（需連按兩次確認，會先列出所有將被刪除的路徑）
    K        停止 session。背景者用官方 `claude stop <id>`（保留對話），互動者送 SIGTERM。
             busy 需連按兩次；自己所在的 session 拒絕終止
    R        清除 job（`claude rm <job-id>`）。連按兩次確認；對話完全不受影響
    o        切換「殘留」檢視（斷線殘留程序 ＋ 對不到 session 的孤兒 job）
    r        重新掃描
    q        離開
"""
import argparse, curses, json, os, pathlib, re, shutil, subprocess, sys, time, unicodedata

CLAUDE = pathlib.Path(os.environ.get("CLAUDE_CONFIG_DIR") or pathlib.Path.home() / ".claude")
PROJECTS = CLAUDE / "projects"
HIST = CLAUDE / "history.jsonl"

# 以 sessionId 命名的其他位置（不存在者自動略過）
SIDE_DIRS = ["file-history", "session-env", "tasks", "todos", "debug", "security", "telemetry"]

# 若本工具是從某個 Claude Code session 內啟動的，這裡會是那條 session 的 UUID
SELF_SESSION = os.environ.get("CLAUDE_CODE_SESSION_ID", "")


SETTINGS = CLAUDE / "settings.json"
DEFAULT_CLEANUP_DAYS = 30       # Claude Code 未設定時的預設保留天數


# ───────────────────────── settings.json：保留期 ─────────────────────────
def read_cleanup_days():
    """回傳 (天數, 是否為明確設定)。讀不到或壞掉一律回預設值。"""
    try:
        v = json.loads(SETTINGS.read_text(encoding="utf-8")).get("cleanupPeriodDays")
        if isinstance(v, int) and v >= 1:
            return v, True
    except Exception:
        pass
    return DEFAULT_CLEANUP_DAYS, False


def write_cleanup_days(days):
    """寫回 settings.json，保留其他設定，改寫前備份。Claude Code 要求最小值為 1。"""
    if days < 1:
        raise ValueError("cleanupPeriodDays 最小值為 1（0 會被 Claude Code 拒絕）")
    data = {}
    if SETTINGS.exists():
        data = json.loads(SETTINGS.read_text(encoding="utf-8"))   # 壞掉就讓例外往上拋
        shutil.copy2(SETTINGS, SETTINGS.with_name(SETTINGS.name + ".bak"))
    data["cleanupPeriodDays"] = days
    SETTINGS.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def days_left(mtime, days):
    """距離 retention sweep 刪除還有幾天（判定依據是檔案 mtime）。"""
    return int((mtime + days * 86400 - time.time()) // 86400)


# ───────────────────────── jobs/：背景 session 的執行狀態 ─────────────────
def scan_jobs():
    """讀 ~/.claude/jobs/，回傳 (sessionId -> job, 全部 job 清單)。

    直接讀檔而不呼叫 `claude agents --json --all`：不需要 daemon 活著、
    沒有子程序開銷，而且看得到 daemon 不知道的孤兒 job。
    """
    by_session, allj = {}, []
    d = CLAUDE / "jobs"
    if not d.is_dir():
        return by_session, allj
    for e in sorted(d.iterdir()):
        if not e.is_dir():
            continue
        try:
            st = json.loads((e / "state.json").read_text(encoding="utf-8"))
        except Exception:
            st = {}
        info = {"job": e.name, "path": e,
                "state": st.get("state", "?"), "detail": st.get("detail", ""),
                "intent": st.get("intent", ""), "worktree": st.get("worktreePath", ""),
                "sessionId": st.get("sessionId", ""), "createdAt": st.get("createdAt", ""),
                "size": sum(f.stat().st_size for f in e.rglob("*") if f.is_file())}
        allj.append(info)
        if info["sessionId"]:
            by_session[info["sessionId"]] = info
    return by_session, allj


def remove_job(job_id):
    """跑官方的 `claude rm <job-id>`——刪job與 worktree，對話保留。"""
    try:
        r = subprocess.run(["claude", "rm", job_id], capture_output=True, text=True, timeout=60)
        if r.returncode == 0:
            return True, f"claude rm {job_id} 完成 —— job已清除，對話保留"
        return False, f"claude rm 失敗：{(r.stderr or r.stdout).strip()[:70]}"
    except Exception as e:
        return False, f"claude rm 失敗：{e}"


def job_related(uuid):
    """jobs/<job-id>/state.json 的 sessionId 精確比對。

    目錄名不是 session UUID，所以只能逐一讀 state.json：
      sessionId 相符           → 整個 job 目錄（含 worktree 路徑紀錄）
      forkParentSessionId 相符 → 只刪 tmp/parent-transcript.jsonl（那是本 session 的副本）
    """
    out, jobs = [], CLAUDE / "jobs"
    if not uuid or not jobs.is_dir():
        return out
    for d in jobs.iterdir():
        if not d.is_dir():
            continue
        try:
            st = json.loads((d / "state.json").read_text(encoding="utf-8"))
        except Exception:
            continue
        if st.get("sessionId") == uuid:
            out.append(d)
        elif st.get("forkParentSessionId") == uuid:
            cp = d / "tmp" / "parent-transcript.jsonl"
            if cp.exists():
                out.append(cp)
    return out


# ───────────────────────── 顯示寬度（CJK 為雙寬） ─────────────────────────
def dwidth(s):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def fit(s, width):
    """截斷到指定顯示寬度並補滿空白；只有真正超長時才加省略號。"""
    if width <= 0:
        return ""
    out, w = "", 0
    for i, c in enumerate(s):
        cw = 2 if unicodedata.east_asian_width(c) in "WF" else 1
        if w + cw > width:                       # 這個字放不下 → 需要截斷
            while out and w + 1 > width:         # 讓出一格給省略號
                w -= 2 if unicodedata.east_asian_width(out[-1]) in "WF" else 1
                out = out[:-1]
            return out + "…" + " " * max(0, width - w - 1)
        out, w = out + c, w + cw
    return out + " " * (width - w)


def ago(ts):
    d = time.time() - ts
    for lim, div, unit in ((60, 1, "秒"), (3600, 60, "分"), (86400, 3600, "時"), (2592000, 86400, "天")):
        if d < lim:
            return f"{int(d // div)}{unit}前"
    return time.strftime("%m-%d", time.localtime(ts))


# ───────────────────────── 資料收集 ─────────────────────────
_CACHE = {}          # path -> (mtime, size, info)


def scan_session(path):
    st = path.stat()
    hit = _CACHE.get(path)
    if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
        return hit[2]
    info = _scan_session_uncached(path)
    _CACHE[path] = (st.st_mtime, st.st_size, info)
    return info


def _scan_session_uncached(path):
    info = {"uuid": path.stem, "path": path, "proj": path.parent,
            "size": path.stat().st_size, "mtime": path.stat().st_mtime,
            "cwd": "", "branch": "", "entry": "", "kind": "", "ver": "", "slug": "",
            "ai": "", "custom": "", "last": "", "msgs": 0, "first": ""}
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            for key, fld in (("cwd", "cwd"), ("gitBranch", "branch"), ("version", "ver"),
                             ("entrypoint", "entry"), ("sessionKind", "kind"), ("slug", "slug")):
                if d.get(key) and not info[fld]:
                    info[fld] = str(d[key])
            for key, fld in (("aiTitle", "ai"), ("customTitle", "custom"), ("lastPrompt", "last")):
                if d.get(key):
                    info[fld] = str(d[key])            # 取最後出現值 = 最新
            if d.get("messageCount"):
                info["msgs"] = d["messageCount"]
            if d.get("type") in ("user", "assistant") and not d.get("isMeta"):
                info["msgs"] = info["msgs"] or 0
            if not info["first"] and d.get("type") == "user" and not d.get("isMeta"):
                c = d.get("message", {}).get("content")
                if isinstance(c, list):
                    c = " ".join(p.get("text", "") for p in c if isinstance(p, dict))
                if isinstance(c, str) and c.strip() and not c.lstrip().startswith("<"):
                    info["first"] = " ".join(c.split())
    return info


def _retention_line(r):
    days, explicit = read_cleanup_days()
    left = days_left(r["mtime"], days)
    tag = "" if explicit else "（預設值）"
    if left < 0:
        return f"已逾期 {-left} 天，下次啟動 Claude Code 時會被清除{tag}"
    return f"{left} 天後（保留期 {days} 天{tag}，自最後修改起算）"


def display_name(s):
    """Claude 給的名稱：使用者命名 > AI 生成標題 > 首個 prompt。"""
    return s["custom"] or s["ai"] or (s["first"][:40] if s["first"] else "(無標題)")


def live_agents():
    """sessionId -> {pid, kind, status, name}"""
    out = {}
    try:
        r = subprocess.run(["claude", "agents", "--json", "--all"],
                           capture_output=True, text=True, timeout=20)
        for a in json.loads(r.stdout or "[]"):
            out[a.get("sessionId")] = a
    except Exception:
        pass
    return out


def load(sort_key="mtime"):
    live = live_agents()
    jobs, _ = scan_jobs()
    rows = [scan_session(p) for p in PROJECTS.glob("*/*.jsonl")] if PROJECTS.is_dir() else []
    for r in rows:
        a = live.get(r["uuid"])
        r["live"] = a
        r["pid"] = a.get("pid") if a else None
        r["status"] = a.get("status", "") if a else ""
        r["runname"] = a.get("name", "") if a else ""
        r["job"] = jobs.get(r["uuid"])
    rows.sort(key=lambda r: r[sort_key], reverse=True)
    return rows


# ───────────────────────── 殘留程序 ─────────────────────────
def ancestors():
    pids, pid = set(), os.getpid()
    while pid and pid != 1:
        pids.add(pid)
        try:
            pid = int((pathlib.Path("/proc") / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()[1])
        except Exception:
            break
    return pids


def proc_info(pid):
    base = pathlib.Path("/proc") / str(pid)
    try:
        cmd = base.joinpath("cmdline").read_bytes().decode("utf-8", "replace").replace("\0", " ").strip()
        stat = base.joinpath("stat").read_text().rsplit(")", 1)[1].split()
        ppid, tty_nr = int(stat[1]), int(stat[4])
        tty = ""
        if tty_nr:
            major, minor = (tty_nr >> 8) & 0xFF, (tty_nr & 0xFF) | ((tty_nr >> 12) & 0xFFF00)
            tty = f"pts/{minor}" if major == 136 else f"tty{minor}"
        return {"pid": pid, "cmd": cmd, "ppid": ppid, "tty": tty}
    except Exception:
        return None


def orphan_jobs():
    """job存在、但對應的 session transcript 不存在。

    注意：「沒有 transcript」本身**不足以**判定是孤兒——剛用 `←` 轉到背景、
    但還沒送出任何訊息的 session 就是這種狀態（job已建立、transcript 尚未寫出）。
    因此還要求它**沒有活著的程序、且不在進行中的狀態**才算孤兒。
    """
    _, allj = scan_jobs()
    known = {p.stem for p in PROJECTS.glob("*/*.jsonl")} if PROJECTS.is_dir() else set()
    live = set(live_agents().keys()) if allj else set()
    out = []
    for j in allj:
        sid = j["sessionId"]
        if sid and sid in known:
            continue                                   # 有對話，正常
        if sid and sid in live:
            continue                                   # daemon 還認得它，不是孤兒
        if j["state"] in ("working", "blocked"):
            continue                                   # 進行中，只是還沒寫出 transcript
        why = ("state.json 缺少 sessionId" if not sid
               else f"對應的 session 已不存在（{sid[:8]}）")
        out.append({**j, "type": "job", "why": why})
    return out


def orphans():
    """SSH 斷線殘留：ppid 已成 1，或 tty 已無登入。"""
    try:
        live_tty = {l.split()[1] for l in subprocess.run(["who"], capture_output=True, text=True).stdout.splitlines() if len(l.split()) > 1}
    except Exception:
        live_tty = set()
    # 背景 agent 本來就沒有 tty、且由 daemon worker 托管，不能算殘留。
    # 用 jobs/ 裡登記的 sessionId 精確排除。
    managed = {j["sessionId"] for j in scan_jobs()[1] if j["sessionId"]}
    skip, found = ancestors(), []
    for d in pathlib.Path("/proc").iterdir():
        if not d.name.isdigit() or int(d.name) in skip:
            continue
        p = proc_info(int(d.name))
        if not p or "claude" not in p["cmd"]:
            continue
        if any(x in p["cmd"] for x in ("bg-pty-host", "bg-spare", "daemon run")):
            continue            # 正常的基礎設施程序
        if any(sid in p["cmd"] for sid in managed):
            continue            # 有job在管的背景 agent，不是殘留
        why = []
        if p["ppid"] == 1:
            why.append("ppid=1（已被 init 收養）")
        if p["tty"] and p["tty"] not in live_tty:
            why.append(f"tty {p['tty']} 已無登入")
        if not p["tty"]:
            why.append("無 tty")
        if why:
            p["why"] = "、".join(why)
            p["type"] = "proc"
            found.append(p)
    return found + orphan_jobs()


# ───────────────────────── plan 檔 ─────────────────────────
def plan_dir(cwd):
    """settings.json 的 plansDirectory（相對 project root）；未設定則為 ~/.claude/plans/。"""
    try:
        rel = json.loads(SETTINGS.read_text(encoding="utf-8")).get("plansDirectory")
        if rel and cwd:
            return pathlib.Path(cwd) / rel
    except Exception:
        pass
    return CLAUDE / "plans"


def plan_files(s, others):
    """該 session 的 plan 檔。

    slug 會隨 fork / branch 一起被複製進新 session，所以同一個 slug 可能有多個擁有者。
    只有「沒有其他 session 使用同一 slug」時才刪，否則會誤刪別人還在用的 plan。
    """
    slug = s.get("slug")
    if not slug:
        return []
    if any(o["uuid"] != s["uuid"] and o.get("slug") == slug for o in others or []):
        return []                                  # 被別的 session 共用 → 保留
    f = plan_dir(s["cwd"]) / f"{slug}.md"
    return [f] if f.exists() else []


# ───────────────────────── 刪除 ─────────────────────────
def delete_targets(s, others=None):
    u, proj = s["uuid"], s["proj"]
    cand = [s["path"], proj / f"{u}.ccr-tip.json", proj / f"{u}.precompact.json", proj / u]
    cand += [CLAUDE / d / u for d in SIDE_DIRS]
    cand += job_related(u)
    cand += plan_files(s, others)
    cand += list((CLAUDE / "todos").glob(f"{u}*.json")) if (CLAUDE / "todos").is_dir() else []
    cand += list((CLAUDE / "security").glob(f"security_warnings_state_{u}.*")) if (CLAUDE / "security").is_dir() else []
    cand += list((CLAUDE / "telemetry").glob(f"*.{u}.*.json")) if (CLAUDE / "telemetry").is_dir() else []
    cand.append(CLAUDE / "debug" / f"{u}.txt")
    seen, out = set(), []
    for c in cand:
        if c not in seen and c.exists():
            seen.add(c)
            out.append(c)
    return out


def history_hits(uuid):
    if not HIST.exists():
        return 0
    n = 0
    for line in HIST.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            if json.loads(line).get("sessionId") == uuid:
                n += 1
        except ValueError:
            pass
    return n


def history_filter_count(uuids):
    """只數不刪，供刪除前的預覽使用。"""
    uuids = set(uuids)
    if not HIST.exists() or not uuids:
        return 0
    n = 0
    for line in HIST.read_text(encoding="utf-8", errors="replace").splitlines():
        t = line.strip()
        if not t:
            continue
        try:
            if json.loads(t).get("sessionId") in uuids:
                n += 1
        except ValueError:
            pass
    return n


TRASH = CLAUDE / ".trash"


def trash_dir():
    """建立本次刪除的回收桶目錄，以時間戳命名。"""
    d = TRASH / time.strftime("%Y%m%d-%H%M%S")
    n, base = 1, d
    while d.exists():
        d = base.with_name(base.name + f"-{n}"); n += 1
    d.mkdir(parents=True)
    return d


def move_to_trash(dest, path):
    """把檔案／目錄搬進回收桶，保留相對 ~/.claude 的結構以便還原。"""
    try:
        rel = path.relative_to(CLAUDE)
    except ValueError:
        rel = pathlib.Path(path.name)
    target = dest / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(path), str(target))
    return rel


def history_apply(uuids, dest):
    """實際改寫 history.jsonl；被移除的行存進回收桶，備份檔帶時間戳不互相覆蓋。"""
    uuids = set(uuids)
    if not HIST.exists() or not uuids:
        return 0
    removed, keep = [], []
    for line in HIST.read_text(encoding="utf-8", errors="replace").splitlines():
        t = line.strip()
        if not t:
            continue
        try:
            (removed if json.loads(t).get("sessionId") in uuids else keep).append(line)
        except ValueError:
            keep.append(line)
    if removed:
        shutil.copy2(HIST, dest / f"history.jsonl.before-{time.strftime('%H%M%S')}")
        (dest / "history-removed.jsonl").write_text("\n".join(removed) + "\n", encoding="utf-8")
        HIST.write_text("\n".join(keep) + "\n", encoding="utf-8")
    return len(removed)


def delete_many(targets, others=None):
    """刪除多個 session。執行中者略過而非中止整批。

    回傳 (成功筆數, 移除路徑數, history 行數, 略過的, 失敗的[(row, 例外)])
    """
    ok, removed, skipped, errors, done = 0, 0, [], [], []
    dest, manifest = trash_dir(), []
    for r in targets:
        if r.get("pid"):
            skipped.append(r)
            continue
        try:
            moved = []
            for t in delete_targets(r, others):
                moved.append(str(move_to_trash(dest, t)))
                removed += 1
            manifest.append({"uuid": r["uuid"], "name": display_name(r),
                             "cwd": r["cwd"], "paths": moved})
            done.append(r["uuid"])
            ok += 1
        except Exception as e:                    # 單筆失敗不影響其餘
            errors.append((r, e))
    hh = history_apply(done, dest) if done else 0
    if done:
        (dest / "manifest.json").write_text(json.dumps(
            {"when": time.strftime("%Y-%m-%d %H:%M:%S"), "sessions": manifest,
             "history_lines": hh,
             "restore": "cp -a <本目錄>/projects <本目錄>/file-history … ~/.claude/  然後把 "
                        "history-removed.jsonl 的內容併回 ~/.claude/history.jsonl"},
            ensure_ascii=False, indent=2), encoding="utf-8")
    return ok, removed, hh, skipped, errors


# Claude Code 開出來的 shell 會帶這些執行期標記，子程序全部繼承。
# 帶著它們啟動互動 session 會被當成子 session 而**關閉 transcript 寫入**
# （畫面只有一行 `Transcript saving is off` 警告，對話照跑、額度照扣、磁碟零痕跡）。
# CLAUDE_CONFIG_DIR 這種真正的設定要保留。
INHERITED_MARKERS = ("CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID",
                     "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_MESSAGING_SOCKET",
                     "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_BRIDGE_SESSION_ID",
                     "CLAUDE_EFFORT")


_VERSION = None


def claude_version():
    """`claude --version` 的版號，只取一次。取不到就回 '?'。"""
    global _VERSION
    if _VERSION is None:
        try:
            out = subprocess.run(["claude", "--version"], capture_output=True,
                                 text=True, timeout=15).stdout or ""
            m = re.search(r"\d+\.\d+\.\d+", out)
            _VERSION = m.group(0) if m else "?"
        except Exception:
            _VERSION = "?"
    return _VERSION


def clean_env(extra=None):
    env = {k: v for k, v in os.environ.items() if k not in INHERITED_MARKERS}
    env.update(extra or {})
    return env


def stop_session(row):
    """停止一條 session，回傳 (方式, 訊息)。

    背景 session 在 `~/.claude/jobs/` 有 job entry（`claude agents --json` 會多一個 `id` 欄位），
    可以用官方的 `claude stop <id>`——走正常關閉流程、保留對話、之後能 `claude attach` 接回。
    互動 session 沒有 job（`claude stop` 會回 "No job matching"），只能送訊號。
    """
    jid = (row.get("live") or {}).get("id")
    if jid:
        try:
            r = subprocess.run(["claude", "stop", jid], capture_output=True, text=True, timeout=30)
            if r.returncode == 0:
                return "stop", f"claude stop {jid} 完成 —— 對話保留，可用 claude attach {jid} 接回"
            return "failed", f"claude stop 失敗：{(r.stderr or r.stdout).strip()[:70]}"
        except Exception as e:
            return "failed", f"claude stop 失敗：{e}"
    os.kill(row["pid"], 15)
    return "kill", f"已送出 SIGTERM 給 pid {row['pid']}（互動 session 無 job，無法用 claude stop）"


def osc52(text):
    """把文字送到終端機所在機器的剪貼簿（SSH 也有效）。"""
    import base64
    payload = base64.b64encode(text.encode()).decode()
    seq = f"\033]52;c;{payload}\a"
    if os.environ.get("TMUX"):
        seq = f"\033Ptmux;\033{seq}\033\\"
    try:
        with open("/dev/tty", "w") as tty:
            tty.write(seq)
            tty.flush()
    except Exception:
        pass


# ───────────────────────── 非互動輸出 ─────────────────────────
def cli_list(rows, as_json=False):
    if as_json:
        print(json.dumps([{k: (str(v) if isinstance(v, pathlib.Path) else v)
                           for k, v in r.items() if k != "live"} for r in rows],
                         ensure_ascii=False, indent=2))
        return
    print(f"{fit('', 4)}{fit('session', 10)}{fit('名稱',34)}{fit('project',22)}"
          f"{fit('大小',8)}{fit('最後活動',10)}")
    print("─" * 88)
    for r in rows:
        mark = ("●" if r["pid"] else " ") + ("▪" if r["kind"] == "bg" else " ") \
               + ("⚙" if r.get("job") else " ")
        print(f"{mark:<3} {r['uuid'][:8]:<10}{fit(display_name(r), 34)}"
              f"{fit(pathlib.Path(r['cwd']).name if r['cwd'] else r['proj'].name, 22)}"
              f"{r['size']//1024:>6}K{ago(r['mtime']):>10}")
    days, explicit = read_cleanup_days()
    soon = [r for r in rows if days_left(r["mtime"], days) <= 7]
    print(f"\n共 {len(rows)} 個 session，{len({r['cwd'] for r in rows})} 個 project，"
          f"執行中 {sum(1 for r in rows if r['pid'])} 個")
    print(f"保留期 cleanupPeriodDays = {days} 天"
          + ("" if explicit else "（未設定，使用預設值）")
          + (f" —— ⚠ {len(soon)} 個 session 將在 7 天內被自動刪除" if soon else ""))


def cli_trash():
    """列出回收桶內容。"""
    if not TRASH.is_dir() or not any(TRASH.iterdir()):
        print("回收桶是空的"); return
    for d in sorted(TRASH.iterdir()):
        mf = d / "manifest.json"
        try:
            man = json.loads(mf.read_text(encoding="utf-8"))
        except Exception:
            print(f"  {d.name}  (無 manifest)"); continue
        print(f"  {d.name}   {man['when']}   {len(man['sessions'])} 條"
              + (f"   history {man['history_lines']} 行" if man.get("history_lines") else ""))
        for x in man["sessions"]:
            print(f"      {x['uuid'][:8]}  {x['name']}   {x.get('cwd','')}")
    print(f"\n還原：./claude-sessions.py --restore <目錄名>")


def cli_restore(name):
    """把某次刪除的內容搬回原位，並把 history 行併回去。"""
    d = TRASH / name
    if not d.is_dir():
        sys.exit(f"找不到 {d}")
    back = 0
    for src in d.rglob("*"):
        if not src.is_file() or src.parent == d:
            continue                                   # manifest / history 備份不還原到原位
        rel = src.relative_to(d)
        dst = CLAUDE / rel
        if dst.exists():
            print(f"  略過（原位已存在）: {rel}"); continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        print(f"  還原 {rel}")
        back += 1
    hr = d / "history-removed.jsonl"
    if hr.exists() and HIST.exists():
        lines = [l for l in HIST.read_text(encoding="utf-8").splitlines() if l.strip()]
        add = [l for l in hr.read_text(encoding="utf-8").splitlines() if l.strip() and l not in lines]
        if add:
            HIST.write_text("\n".join(lines + add) + "\n", encoding="utf-8")
            print(f"  併回 history.jsonl {len(add)} 行")
    print(f"\n完成：還原 {back} 個路徑。回收桶目錄保留在 {d}，確認無誤後可自行刪除。")


def cli_orphans(items):
    if not items:
        print("沒有殘留的 claude 程序（全部都掛在活著的登入下）")
        return
    for p in items:
        if p.get("type") == "job":
            print(f"job  {p['job']:<12} {p['why']}")
            print(f"      state={p['state']}  {p['size']} bytes  → claude rm {p['job']}")
        else:
            print(f"程序  {p['pid']:<12} tty={p['tty'] or '?':<8} {p['why']}")
            print(f"      {p['cmd'][:96]}")


# ───────────────────────── TUI ─────────────────────────
class UI:
    def __init__(self, stdscr):
        self.s = stdscr
        self.rows = load()
        self.orph = orphans()
        self.mode = "sessions"          # sessions | orphans
        self.sel = 0
        self.top = 0
        self.query = ""
        self.searching = False
        self.editing_days = False       # 正在輸入新的 cleanupPeriodDays
        self.daybuf = ""
        self.msg = ""
        self.pending_delete = None      # 需連按兩次 d
        self.pending_kill = None        # busy session 需連按兩次 K
        self.pending_rm = None          # 清除 job需連按兩次 R
        self.detail = None
        self.picked = set()             # 已選取的 uuid
        self.grouped = False            # 依 project 分組
        self.collapsed = set()          # 收合中的 group（以 cwd 為鍵）

    # ---------- 資料 ----------
    def items(self):
        if self.mode == "orphans":
            return self.orph
        if not self.query:
            return self.rows
        q = self.query.lower()
        return [r for r in self.rows
                if q in display_name(r).lower() or q in r["uuid"].lower()
                or q in (r["cwd"] or "").lower()]

    def display(self):
        """回傳扁平化的顯示清單：[("header", cwd, 統計) | ("session", row) | ("orphan", p)]

        游標要能在標題列與資料列之間移動，所以不能只是把 rows 分組——
        必須攤平成單一清單，每個元素標明種類。
        """
        items = self.items()
        if self.mode == "orphans":
            return [("orphan", p, None) for p in items]
        if not self.grouped:
            return [("session", r, None) for r in items]

        groups = {}
        for r in items:
            groups.setdefault(r["cwd"] or f"({r['proj'].name})", []).append(r)
        out = []
        for cwd in sorted(groups, key=lambda k: max(x["mtime"] for x in groups[k]), reverse=True):
            rows = groups[cwd]
            stat = {"n": len(rows), "size": sum(x["size"] for x in rows),
                    "live": sum(1 for x in rows if x["pid"])}
            out.append(("header", cwd, stat))
            if cwd not in self.collapsed:
                out += [("session", r, None) for r in rows]
        return out

    def current(self):
        d = self.display()
        if 0 <= self.sel < len(d):
            kind, obj, _ = d[self.sel]
            return obj if kind in ("session", "orphan") else None
        return None

    def current_entry(self):
        d = self.display()
        return d[self.sel] if 0 <= self.sel < len(d) else (None, None, None)

    def refresh_data(self):
        self.rows, self.orph = load(), orphans()
        self.pending_delete = self.pending_kill = self.pending_rm = None

    # ---------- 繪製 ----------
    def put(self, y, x, text, attr=0):
        h, w = self.s.getmaxyx()
        if 0 <= y < h and x < w:
            try:
                self.s.addstr(y, x, fit(text, w - x - 1), attr)
            except curses.error:
                pass

    def draw(self):
        self.s.erase()
        h, w = self.s.getmaxyx()
        entries = self.display()
        items = self.items()
        self.sel = max(0, min(self.sel, len(entries) - 1)) if entries else 0
        body = h - 5
        if self.sel < self.top:
            self.top = self.sel
        elif self.sel >= self.top + body:
            self.top = self.sel - body + 1

        # 標題列
        if self.mode == "sessions":
            live = sum(1 for r in self.rows if r["pid"])
            days, explicit = read_cleanup_days()
            soon = sum(1 for r in self.rows if days_left(r["mtime"], days) <= 7)
            stale = sum(1 for r in self.rows if r.get("job") and not r["pid"]) + len(orphan_jobs())
            picked = [r for r in self.rows if r["uuid"] in self.picked]
            psize = sum(r["size"] for r in picked)
            title = (f" claude-sessions  ·  Claude Code {claude_version()}   "
                     f"{len(items)}/{len(self.rows)} sessions   執行中 {live}"
                     + (f"   已選 {len(picked)} 筆 / {psize//1024} KB" if picked else "")
                     + f"   保留 {days} 天{'' if explicit else '(預設)'}"
                     + (f"   ⚠ {soon} 個將於 7 天內清除" if soon else "")
                     + (f"   ⚙ {stale} 個 job 可清理" if stale else "") + " ")
        else:
            np_ = sum(1 for x in self.orph if x.get("type") != "job")
            nj = len(self.orph) - np_
            title = (f" claude-sessions  ·  Claude Code {claude_version()}   殘留 {len(self.orph)} 項"
                     f"（程序 {np_} · job {nj}） ")
        self.put(0, 0, title, curses.A_REVERSE | curses.A_BOLD)

        # 欄位標題
        if self.mode == "sessions":
            hdr = ("    " + fit("session", 10) + fit("名稱", 32)
                   + ("" if self.grouped else fit("project", 20))
                   + fit("大小", 9) + fit("訊息", 6) + fit("最後活動", 10))
            if self.grouped:
                hdr = "  " + hdr
        else:
            hdr = "   " + fit("類型", 6) + fit("識別碼", 12) + fit("原因", 46)
        self.put(1, 0, hdr, curses.A_DIM | curses.A_UNDERLINE)

        # 內容
        for i, ent in enumerate(entries[self.top:self.top + body]):
            y, idx = 2 + i, self.top + i
            attr = curses.A_REVERSE if idx == self.sel else 0
            kind, it, stat = ent
            if kind == "header":
                arrow = "▸" if it in self.collapsed else "▾"
                line = (f" {arrow} {fit(it, 46)}{stat['n']:>3} 個 session"
                        f"{stat['size']//1024:>8} KB"
                        + (f"   執行中 {stat['live']}" if stat["live"] else ""))
                self.put(y, 0, line, attr | curses.A_BOLD)
                continue
            if kind == "session":
                indent = "  " if self.grouped else ""
                mark = ("●" if it["pid"] else " ") + ("▪" if it["kind"] == "bg" else " ") \
                       + ("⚙" if it.get("job") else " ")
                tick = "✓" if it["uuid"] in self.picked else " "
                proj = "" if self.grouped else fit(
                    pathlib.Path(it["cwd"]).name if it["cwd"] else it["proj"].name, 20)
                line = (f"{tick}{mark} {indent}{it['uuid'][:8]:<10}{fit(display_name(it), 32)}{proj}"
                        f"{it['size']//1024:>6}K  {it['msgs'] or '-':>4}  {ago(it['mtime']):>8}")
            else:                                   # 殘留檢視
                if it.get("type") == "job":
                    line = f"   {'job':<6}{it['job']:<12}{fit(it['why'], 46)}"
                else:
                    line = f"   {'程序':<6}{it['pid']:<12}{fit('tty ' + (it['tty'] or '?'), 12)}{fit(it['why'], 40)}"
            self.put(y, 0, line, attr)

        if not entries:
            self.put(3, 3, "（沒有符合的項目）", curses.A_DIM)

        # 底部
        if self.editing_days:
            self.put(h - 3, 0, f"cleanupPeriodDays（天，最小 1，Enter 確認 / Esc 取消）: {self.daybuf}▏",
                     curses.A_BOLD)
        elif self.searching:
            self.put(h - 3, 0, f"搜尋: {self.query}▏", curses.A_BOLD)
        elif self.msg:
            self.put(h - 3, 0, self.msg, curses.A_BOLD)
        if self.mode == "sessions":
            k1 = "Enter 開啟   n 新開   N 新開(不留)   i 詳情   Space 選取   a 全選"
            k2 = "Tab 分組    / 搜尋   d 刪除        K 停止   R 清 job    o 殘留   q 離開"
        else:
            k1 = "j/k 移動    K 終止程序   R 清 job"
            k2 = "o 回 session   r 重掃   q 離開"
        self.put(h - 2, 0, k1, curses.A_REVERSE)
        self.put(h - 1, 0, k2, curses.A_REVERSE)

        if self.detail:
            self.draw_overlay(self.detail)
        self.s.refresh()

    def draw_overlay(self, lines):
        h, w = self.s.getmaxyx()
        bw = min(w - 4, max((dwidth(l) for l in lines), default=20) + 4)
        bh = min(h - 4, len(lines) + 2)
        y0, x0 = (h - bh) // 2, (w - bw) // 2
        for y in range(bh):
            self.put(y0 + y, x0, " " * bw, curses.A_REVERSE)
        for i, l in enumerate(lines[:bh - 2]):
            self.put(y0 + 1 + i, x0 + 2, fit(l, bw - 4), curses.A_REVERSE)

    # ---------- 動作 ----------
    def act_detail(self):
        r = self.current()
        if not r or self.mode != "sessions":
            return
        tgt = delete_targets(r, self.rows)
        hh = history_hits(r["uuid"])
        lines = [
            f"UUID       {r['uuid']}",
            f"名稱       {display_name(r)}" + ("  (使用者命名)" if r["custom"] else "  (AI 生成)"),
            f"cwd        {r['cwd'] or '(未知)'}",
            f"project    {r['proj'].name}",
            f"分支/版本  {r['branch'] or '-'} / {r['ver'] or '-'}",
            f"來源       {r['entry'] or '-'}" + ("  背景 session" if r["kind"] == "bg" else ""),
            f"大小/訊息  {r['size']//1024} KB / {r['msgs'] or '-'} 則",
            f"最後活動   {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['mtime']))}",
            f"自動刪除   {_retention_line(r)}",
            f"執行中     pid {r['pid']} ({r['status']}) 名稱 {r['runname']}" if r["pid"] else "執行中     否",
            "",
            f"首個 prompt  {r['first'][:60] or '-'}",
            f"最後 prompt  {(r['last'] or '')[:60] or '-'}",
            "",
            f"刪除會移除 {len(tgt)} 個路徑" + (f" + history.jsonl {hh} 行" if hh else ""),
        ] + [f"   {t}" for t in tgt[:8]]
        j = r.get("job")
        if j:
            lines += ["", "── job──────────────",
                      f"job id     {j['job']}",
                      f"狀態       {j['state']}" + (f"  ·  {j['detail']}" if j["detail"] else ""),
                      f"建立       {j['createdAt'][:19].replace('T', ' ')}",
                      f"大小       {j['size']} bytes",
                      f"worktree   {j['worktree'] or '（無）'}"
                      + ("   ⚠ R 會一併刪除" if j["worktree"] else ""),
                      f"指令       {(j['intent'] or '-')[:56]}",
                      "按 R 清 job（對話不受影響）"]
        else:
            lines += ["", "job       無（已 rm 或非背景 session）"]
        lines.append("")
        lines.append("按任意鍵關閉")
        self.detail = lines

    def act_delete(self):
        if self.mode != "sessions":
            return
        batch = [r for r in self.rows if r["uuid"] in self.picked]
        if not batch:
            r = self.current()
            if not r:
                return
            batch = [r]

        key = ",".join(sorted(r["uuid"] for r in batch))
        alive = [r for r in batch if r["pid"]]
        dead = [r for r in batch if not r["pid"]]

        if not dead:
            self.msg = ("⚠ 選取的 session 全部都在執行中，無可刪除的。"
                        "先按 K 終止，或到 claude agents 按 Ctrl+X 兩次。")
            return

        if self.pending_delete != key:
            self.pending_delete = key
            paths = sum(len(delete_targets(r, self.rows)) for r in dead)
            hh = history_filter_count([r["uuid"] for r in dead])
            names = "、".join(f"{r['uuid'][:8]} {display_name(r)}" for r in dead[:4])
            if len(dead) > 4:
                names += f" …等 {len(dead)} 個"
            self.msg = (f"⚠ 將刪除：{names}"
                        + f"（共 {paths} 個路徑" + (f" + history {hh} 行" if hh else "") + "）"
                        + (f"，{len(alive)} 個執行中會略過" if alive else "")
                        + " —— 可從 ~/.claude/.trash 還原 —— 再按一次 d 確認")
            return

        ok, removed, hh, skipped, errors = delete_many(batch, self.rows)
        self.pending_delete = None
        self.picked -= {r["uuid"] for r in batch}
        parts = [f"已刪除 {ok} 個 session、{removed} 個路徑"]
        if hh:
            parts.append(f"history.jsonl {hh} 行")
        if skipped:
            parts.append(f"略過執行中 {len(skipped)} 個")
        if errors:
            parts.append(f"⚠ 失敗 {len(errors)} 個：{errors[0][1]}")
        self.msg = "，".join(parts)
        self.refresh_data()

    def act_kill(self):
        it = self.current()
        if not it:
            return
        if self.mode == "orphans" and it.get("type") == "job":
            self.msg = "這是 job 不是程序 —— 請按 R 清除"
            return
        pid = it.get("pid") if self.mode == "sessions" else it["pid"]
        if not pid:
            self.msg = "此 session 沒有執行中的程序"
            return

        # 防護 1：不能殺掉自己所在的 session（或本程序的祖先）
        if (self.mode == "sessions" and SELF_SESSION and it["uuid"] == SELF_SESSION) or pid in ancestors():
            self.msg = "⛔ 這是你正在使用的 session，拒絕終止"
            return

        # 防護 2：busy 的 session 會中斷當前回合，比照 d 要求連按兩次
        if self.mode == "sessions" and it.get("status") == "busy" and self.pending_kill != pid:
            self.pending_kill = pid
            self.msg = (f"⚠ pid {pid} 正在執行中（busy），終止會中斷當前回合 —— "
                        "再按一次 K 確認，其他鍵取消")
            return

        try:
            if self.mode == "sessions":
                _, self.msg = stop_session(it)
            else:                                  # 殘留程序沒有 job，只能送訊號
                os.kill(pid, 15)
                self.msg = f"已送出 SIGTERM 給 pid {pid}"
            self.pending_kill = None
            time.sleep(0.5)
            self.refresh_data()
        except Exception as e:
            self.msg = f"終止失敗: {e}"

    def act_rm(self):
        """清除 job（`claude rm <job-id>`）。對話完全不受影響。"""
        if self.mode == "orphans":
            it = self.current()
            if not it or it.get("type") != "job":
                self.msg = "此項目不是job"
                return
            jobs = [it]
        else:
            picked = [r for r in self.rows if r["uuid"] in self.picked and r.get("job")]
            if not picked:
                r = self.current()
                if not r:
                    return
                if not r.get("job"):
                    self.msg = "此 session 沒有job（已 rm 或非背景 session）"
                    return
                if r["pid"]:
                    self.msg = "⚠ job仍在執行中 —— 請先按 K 停止，再按 R 清 job"
                    return
                picked = [r]
            else:
                alive = [r for r in picked if r["pid"]]
                if alive:
                    self.msg = f"⚠ {len(alive)} 個 job 仍在執行中 —— 請先按 K 停止"
                    return
            jobs = [r["job"] for r in picked]

        key = ",".join(sorted(j["job"] for j in jobs))
        wt = [j for j in jobs if j["worktree"]]
        if self.pending_rm != key:
            self.pending_rm = key
            self.msg = (f"⚠ 將清除 {len(jobs)} 個 job（對話保留）"
                        + (f"，並刪除 {len(wt)} 個 worktree：{wt[0]['worktree']}" if wt else "")
                        + " —— 再按一次 R 確認")
            return

        ok, fail = 0, []
        for j in jobs:
            good, msg = remove_job(j["job"])
            ok += 1 if good else 0
            if not good:
                fail.append(msg)
        self.pending_rm = None
        self.msg = f"已清除 {ok} 個 job" + (f"；{len(fail)} 個失敗：{fail[0]}" if fail else "")
        self.refresh_data()

    def act_open(self):
        """在這個終端機接續／接管選中的 session，離開後回到 TUI。

        依兩個維度決定指令（見 session-project-model.md §2.1）：
          未執行            → cd <cwd> && claude -r <session-uuid>
          背景執行中        → claude attach <job-id>（接管既有程序）
          互動執行中        → 拒絕（被別的終端機佔著，硬接會變兩個寫入者）
        """
        if self.mode != "sessions":
            return
        r = self.current()
        if not r:
            return
        job = r.get("job") or {}
        if r["pid"] and r["kind"] != "bg":
            self.msg = (f"⛔ 這條互動 session 正被 pid {r['pid']} 使用中 —— "
                        "硬接會讓兩個程序寫同一個檔。請回到那個終端機，或改用 --fork-session。")
            return
        if r["pid"] and job.get("job"):
            cmd, cwd, what = ["claude", "attach", job["job"]], r["cwd"] or None, f"attach {job['job']}"
        elif r["pid"]:
            self.msg = f"⛔ 執行中但找不到 job（pid {r['pid']}），無法接管"
            return
        else:
            cmd = ["claude", "-r", r["uuid"]]
            cwd = r["cwd"] if r["cwd"] and pathlib.Path(r["cwd"]).is_dir() else None
            what = f"-r {r['uuid'][:8]}"

        self.spawn(cmd, cwd, what)

    def spawn(self, cmd, cwd, what, extra_env=None):
        """交出終端機跑 claude，離開後收回並重新掃描。"""
        env = clean_env(extra_env)
        curses.endwin()
        print(f"\n→ {' '.join(cmd)}" + (f"   (cwd: {cwd})" if cwd else ""), flush=True)
        try:
            subprocess.run(cmd, cwd=cwd, env=env)
        except Exception as e:
            print(f"啟動失敗: {e}", flush=True)
            time.sleep(2)
        finally:
            curses.flushinp()
            self.s.clear()
            self.s.refresh()
        self.msg = f"已從 {what} 返回"
        self.refresh_data()

    def act_new(self, persist=True):
        """在選中 session 的 cwd 開一條新的 session。

        persist=False 時設 CLAUDE_CODE_SKIP_PROMPT_HISTORY=1 —— 對話照跑但完全不落地。
        （`--no-session-persistence` 只能配 `--print`，互動模式必須走環境變數。）
        """
        r = self.current() if self.mode == "sessions" else None
        cwd = (r or {}).get("cwd") or os.getcwd()
        if not pathlib.Path(cwd).is_dir():
            cwd = os.getcwd()
        extra = None if persist else {"CLAUDE_CODE_SKIP_PROMPT_HISTORY": "1"}
        self.spawn(["claude"], cwd, "新 session" + ("" if persist else "（未保留）"), extra)

    def act_copy(self):
        r = self.current()
        if r and self.mode == "sessions":
            osc52(r["uuid"])
            self.msg = f"已複製 {r['uuid']} 到剪貼簿（OSC 52）"

    # ---------- 主迴圈 ----------
    def run(self):
        curses.curs_set(0)
        self.s.keypad(True)
        while True:
            self.draw()
            # get_wch() 對可見字元回傳 str（含中日韓多位元組），特殊鍵回傳 int。
            # 舊版用 getch() 逐 byte 取字，中文會碎成 UTF-8 的個別 byte。
            try:
                key = self.s.get_wch()
            except curses.error:
                continue
            if isinstance(key, str):
                ch, c = key, (ord(key) if len(key) == 1 else -1)
            else:
                ch, c = None, key

            if self.detail:
                self.detail = None
                continue

            if self.editing_days:
                if c in (10, 13, curses.KEY_ENTER):
                    self.editing_days = False
                    try:
                        write_cleanup_days(int(self.daybuf))
                        self.msg = (f"已設定 cleanupPeriodDays = {int(self.daybuf)} 天"
                                    f"（備份於 settings.json.bak），下次啟動 Claude Code 生效")
                    except Exception as e:
                        self.msg = f"設定失敗: {e}"
                elif c == 27:
                    self.editing_days = False
                elif c in (curses.KEY_BACKSPACE, 127, 8):
                    self.daybuf = self.daybuf[:-1]
                elif ch and ch.isdigit():
                    self.daybuf += ch
                continue

            if self.searching:
                if c in (10, 13, curses.KEY_ENTER):
                    self.searching = False
                elif c == 27:
                    self.searching, self.query = False, ""
                elif c in (curses.KEY_BACKSPACE, 127, 8):
                    self.query = self.query[:-1]
                elif ch and ch.isprintable():
                    self.query += ch
                self.sel = 0
                continue

            if c not in (ord("d"),):
                self.pending_delete = None
            if c not in (ord("K"),):
                self.pending_kill = None
            if c not in (ord("R"),):
                self.pending_rm = None
            if c not in (ord("d"), ord("K"), ord("R")):
                self.msg = ""

            items = self.items()
            entries = self.display()
            if c == ord("q"):
                return
            elif c == 27:                       # Esc 階梯：搜尋 → 選取 → 離開
                if self.query:
                    self.query = ""
                elif self.picked:
                    self.picked.clear()
                    self.msg = "已清除選取"
                else:
                    return
            elif c in (curses.KEY_DOWN, ord("j")):
                self.sel = min(self.sel + 1, max(0, len(entries) - 1))
            elif c in (curses.KEY_UP, ord("k")):
                self.sel = max(self.sel - 1, 0)
            elif c == curses.KEY_NPAGE:
                self.sel = min(self.sel + 10, max(0, len(entries) - 1))
            elif c == curses.KEY_PPAGE:
                self.sel = max(self.sel - 10, 0)
            elif c == ord("g"):
                self.sel = 0
            elif c == ord("G"):
                self.sel = max(0, len(entries) - 1)
            elif c == ord(" ") and self.mode == "sessions":
                kind, obj, _ = self.current_entry()
                if kind == "session":
                    self.picked.symmetric_difference_update({obj["uuid"]})
                    self.sel = min(self.sel + 1, max(0, len(entries) - 1))
                elif kind == "header":          # 在標題列上 → 整組切換
                    grp = {r["uuid"] for r in items
                           if (r["cwd"] or f"({r['proj'].name})") == obj}
                    self.picked = (self.picked - grp) if grp <= self.picked else (self.picked | grp)
            elif c == ord("\t") and self.mode == "sessions":
                self.grouped = not self.grouped
                self.sel = self.top = 0
                self.msg = "分組檢視" if self.grouped else "平面檢視"
            elif c in (curses.KEY_RIGHT, curses.KEY_LEFT) and self.grouped:
                kind, obj, _ = self.current_entry()
                if kind == "header":
                    self.collapsed.discard(obj) if c == curses.KEY_RIGHT else self.collapsed.add(obj)
                elif kind == "session" and c == curses.KEY_LEFT:
                    # 在子項目上按 ← → 收合所屬 group 並把游標移回標題列
                    cwd = obj["cwd"] or f"({obj['proj'].name})"
                    self.collapsed.add(cwd)
                    for i, e in enumerate(self.display()):
                        if e[0] == "header" and e[1] == cwd:
                            self.sel = i
                            break
            elif c == ord("a") and self.mode == "sessions":
                vis = {r["uuid"] for r in items}
                if vis <= self.picked:          # 已全選 → 取消
                    self.picked -= vis
                else:
                    self.picked |= vis
            elif c == ord("c"):
                days, _ = read_cleanup_days()
                self.editing_days, self.daybuf = True, str(days)
            elif c == ord("/") and self.mode == "sessions":
                self.searching, self.query = True, ""
            elif c in (10, 13, curses.KEY_ENTER):
                self.act_open()
            elif c == ord("i"):
                self.act_detail()
            elif c == ord("n"):
                self.act_new(persist=True)
            elif c == ord("N"):
                self.act_new(persist=False)
            elif c == ord("d"):
                self.act_delete()
            elif c == ord("K"):
                self.act_kill()
            elif c == ord("R"):
                self.act_rm()
            elif c == ord("y"):
                self.act_copy()
            elif c == ord("o"):
                self.mode = "orphans" if self.mode == "sessions" else "sessions"
                self.sel = self.top = 0
            elif c == ord("r"):
                self.refresh_data()
                self.msg = "已重新掃描"


def main():
    ap = argparse.ArgumentParser(description="Claude Code session TUI 管理工具")
    ap.add_argument("--list", action="store_true", help="非互動列出所有 session")
    ap.add_argument("--orphans", action="store_true", help="只列殘留程序")
    ap.add_argument("--json", action="store_true", help="以 JSON 輸出")
    ap.add_argument("--cwd", metavar="關鍵字", help="只列 cwd 含此字串的 session")
    ap.add_argument("--entry", metavar="來源", help="只列此 entrypoint（cli / claude-vscode …）")
    ap.add_argument("--trash", action="store_true", help="列出回收桶內容")
    ap.add_argument("--restore", metavar="目錄名", help="從回收桶還原某次刪除")
    ap.add_argument("--cleanup-days", type=int, metavar="N",
                    help="設定 settings.json 的 cleanupPeriodDays（最小 1）後結束")
    a = ap.parse_args()

    if a.trash:
        cli_trash(); return
    if a.restore:
        cli_restore(a.restore); return

    if a.cleanup_days is not None:
        try:
            write_cleanup_days(a.cleanup_days)
            print(f"已設定 cleanupPeriodDays = {a.cleanup_days} 天（約 {a.cleanup_days/365:.1f} 年）"
                  f"，備份於 {SETTINGS.name}.bak")
        except Exception as e:
            sys.exit(f"設定失敗: {e}")
        return

    if a.orphans:
        items = orphans()
        print(json.dumps(items, ensure_ascii=False, indent=2)) if a.json else cli_orphans(items)
        return
    def filtered():
        rows = load()
        if a.cwd:
            rows = [r for r in rows if a.cwd in (r["cwd"] or "")]
        if a.entry:
            rows = [r for r in rows if r["entry"] == a.entry]
        return rows

    if a.list or a.json or a.cwd or a.entry or not sys.stdout.isatty():
        cli_list(filtered(), as_json=a.json)
        return

    import locale
    locale.setlocale(locale.LC_ALL, "")
    curses.wrapper(lambda scr: UI(scr).run())


if __name__ == "__main__":
    main()
