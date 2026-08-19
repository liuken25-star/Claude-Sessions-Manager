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
    L        切換介面語言（中文／English／日本語，選擇會記住）
    T        切換配色主題（default／solarized／gruvbox／nord／dracula…，選擇會記住）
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



# ───────────────────────── i18n ─────────────────────────
# 介面語言。自動偵測自 LC_ALL / LC_MESSAGES / LANG，可用 --lang 或 TUI 的 L 鍵切換，
# 選擇會存進 ~/.config/claude-sessions/config.json。註解與 docstring 維持中文（給維護者看）。
# 畫面上非資料列的列數：標題列 + 欄位列 + 訊息列 + 兩列選單。
# test-compat 的版面斷言會 import 這個常數來算資料列範圍——
# 兩邊各寫一次的話，哪天頁尾行數變了斷言會靜默失準。
LABEL_W = 13     # 詳情面板的標籤欄寬（日文最長：「最初の prompt」13 欄）
CHROME_ROWS = 5

LANGS = ("zh", "en", "ja")
LANG_LABEL = {"zh": "中文", "en": "English", "ja": "日本語"}
CONFIG = pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or (pathlib.Path.home() / ".config")) \
    / "claude-sessions" / "config.json"

STR = {
 # ── 時間 ──
 "ago_s":   ("{n}秒前", "{n}s ago", "{n}秒前"),
 "ago_m":   ("{n}分前", "{n}m ago", "{n}分前"),
 "ago_h":   ("{n}時前", "{n}h ago", "{n}時間前"),
 "ago_d":   ("{n}天前", "{n}d ago", "{n}日前"),
 # ── 欄位 ──
 "c_sess":  ("session", "session", "session"),
 "c_name":  ("名稱", "Name", "名前"),
 "c_proj":  ("project", "project", "project"),
 "c_src":   ("來源", "Source", "ソース"),
 "c_size":  ("大小", "Size", "サイズ"),
 "c_msgs":  ("訊息", "Msgs", "件数"),
 "c_last":  ("最後活動", "Last seen", "最終活動"),
 "c_kind":  ("類型", "Kind", "種類"),
 "c_id":    ("識別碼", "ID", "ID"),
 "c_why":   ("原因", "Reason", "理由"),
 "k_proc":  ("程序", "process", "プロセス"),
 "k_job":   ("job", "job", "job"),
 # ── 摘要 ──
 "sum":     ("共 {n} 個 session，{p} 個 project，執行中 {r} 個",
             "{n} sessions, {p} projects, {r} running",
             "{n} セッション、{p} プロジェクト、実行中 {r}"),
 "retain":  ("保留期 cleanupPeriodDays = {d} 天", "Retention: cleanupPeriodDays = {d} days",
             "保持期間 cleanupPeriodDays = {d} 日"),
 "default_v": ("（未設定，使用預設值）", " (unset, using default)", "（未設定・既定値）"),
 "soon_cli": (" —— ⚠ {n} 個 session 將在 7 天內被自動刪除",
              "  ⚠ {n} session(s) will be auto-deleted within 7 days",
              " —— ⚠ {n} 件が 7 日以内に自動削除されます"),
 # ── 標題列 ──
 "t_sess":  ("{shown}/{total} sessions   執行中 {live}",
             "{shown}/{total} sessions   {live} running",
             "{shown}/{total} sessions   実行中 {live}"),
 "t_pick":  ("   已選 {n} 筆 / {kb} KB", "   {n} selected / {kb} KB", "   {n} 件選択 / {kb} KB"),
 "t_ret":   ("   保留 {d} 天{tag}", "   retention {d}d{tag}", "   保持 {d} 日{tag}"),
 "t_def":   ("(預設)", "(default)", "(既定)"),
 "t_soon":  ("   ⚠ {n} 個將於 7 天內清除", "   ⚠ {n} expiring within 7d", "   ⚠ {n} 件が 7 日以内に削除"),
 "t_jobs":  ("   ⚙ {n} 個 job 可清理", "   ⚙ {n} job(s) to clean", "   ⚙ {n} 件の job を整理可能"),
 "t_orph":  ("殘留 {n} 項（程序 {p} · job {j}）", "{n} leftover ({p} proc · {j} job)",
             "残留 {n} 件（プロセス {p}・job {j}）"),
 # ── 選單 ──
 # P 放第一列而非跟 d/K/R 同列：第二列已經 85～89 欄寬，再加會把右側的鍵
 # 擠出 100 欄以外，窄終端機就看不到了。
 "menu1":   ("Enter 開啟   v 檢視對話   E 匯出   i 詳情   n 新開   N 新開(不留)   Space 選取   a 全選",
             "Enter open  v view chat  E export  i info  n new  N new(no save)  Space select  a all",
             "Enter 開く  v 会話表示  E 書き出し  i 詳細  n 新規  N 新規(保存なし)  Space 選択  a 全選択"),
 "menu2":   ("Tab 分組   / 搜尋   d 刪除   K 停止   R 清 job   o 殘留   t 回收桶   L 語言   T 主題   q 離開",
             "Tab group  / search  d delete  K stop  R clean job  o leftover  t trash  L lang  T theme  q quit",
             "Tab グループ / 検索  d 削除  K 停止  R job 整理  o 残留  t ゴミ箱  L 言語  T テーマ  q 終了"),
 "menu1o":  ("j/k 移動   i 詳情   K 終止程序   R 清 job",
             "j/k move   i info   K kill proc   R clean job",
             "j/k 移動   i 詳細   K プロセス終了   R job 整理"),
 "menu2o":  ("o 回 session   r 重掃   L 語言   q 離開", "o back   r rescan   L lang   q quit",
             "o 戻る   r 再スキャン   L 言語   q 終了"),
 # ── 一般訊息 ──
 "empty":   ("（沒有符合的項目）", "(nothing matches)", "（該当なし）"),
 "notitle": ("(無標題)", "(untitled)", "(無題)"),
 "search":  ("搜尋: ", "Search: ", "検索: "),
 "t_trash":  ("回收桶 {n} 批（{s}）", "{n} trash batches ({s})", "ゴミ箱 {n} 件（{s}）"),
 "c_when":   ("刪除時間", "Deleted", "削除日時"),
 "c_batch":  ("批次", "Batch", "バッチ"),
 "c_cnt":    ("內容", "Contents", "内容"),
 "tr_sess":  ("{n} 條", "{n} sess", "{n} 件"),
 "tr_files": ("{n} 檔", "{n} files", "{n} ファイル"),
 "tr_none":  ("（回收桶是空的）", "(trash is empty)", "（ゴミ箱は空です）"),
 "tr_ask":   ("⚠ 將還原「{p}」：{n} 條 session（現存同名檔案不覆蓋）—— 再按一次 Enter 確認",
               "⚠ Will restore \"{p}\": {n} session(s); existing files are never overwritten "
               "— press Enter again",
               "⚠「{p}」を復元：{n} 件（既存ファイルは上書きしません）—— もう一度 Enter"),
 "tr_ok":    ("已還原 {n} 個路徑、{h} 行 history（略過 {s} 個已存在）",
               "Restored {n} paths and {h} history lines ({s} already existed)",
               "{n} パスと history {h} 行を復元（{s} 件は既存のためスキップ）"),
 "tr_rmask": ("⚠ 將永久刪除回收桶批次「{p}」（{n} 個檔案，無法還原）—— 再按一次 d 確認",
               "⚠ Will permanently delete trash batch \"{p}\" ({n} files, unrecoverable) "
               "— press d again",
               "⚠ ゴミ箱バッチ「{p}」を完全削除（{n} ファイル、復元不可）—— もう一度 d"),
 "tr_rmok":  ("已永久刪除 {p}", "Permanently deleted {p}", "{p} を完全削除しました"),
 "tr_fail":  ("失敗：{e}", "Failed: {e}", "失敗：{e}"),
 "menu1t":   ("j/k 移動   Enter 還原   i 內容   d 永久刪除",
               "j/k move   Enter restore   i contents   d delete forever",
               "j/k 移動   Enter 復元   i 内容   d 完全削除"),
 "menu2t":   ("t 回 session   r 重掃   L 語言   q 離開", "t back   r rescan   L lang   q quit",
               "t 戻る   r 再スキャン   L 言語   q 終了"),
 "d_t_when": ("刪除時間", "Deleted at", "削除日時"),
 "d_t_dir":  ("回收桶目錄", "Trash dir", "ゴミ箱"),
 "d_t_files":("檔案數", "Files", "ファイル数"),
 "d_t_hist": ("history 行", "history lines", "history 行"),
 "d_t_sess": ("這批的 session：", "Sessions in it:", "含まれる session："),
 "d_t_nomani":("（沒有 manifest —— 舊版或中斷的刪除，仍可還原檔案）",
                "(no manifest — an old or interrupted delete; files can still be restored)",
                "（manifest なし —— 旧版または中断された削除。ファイルは復元可能）"),
 "op_emptydir":("（空目錄）", "(empty directory)", "（空のディレクトリ）"),
 "op_gone":  ("⛔ 路徑不存在：{p}", "⛔ Path is gone: {p}", "⛔ パスが存在しません：{p}"),
 "op_toobig":("⛔ 檔案太大（{n} MB），不在這裡開", "⛔ Too large ({n} MB) to open here",
               "⛔ ファイルが大きすぎます（{n} MB）"),
 "op_fail":  ("開啟失敗：{e}", "Cannot open: {e}", "開けません：{e}"),
 "v_user":   ("你", "You", "あなた"),
 "v_assistant":("Claude", "Claude", "Claude"),
 "v_meta":   ("（系統注入）", "(injected)", "（システム注入）"),
 "v_toolrole":("（工具結果）", "(tool result)", "（ツール結果）"),
 "v_think0": ("〔思考（內容未存檔）〕", "[thinking, not persisted]", "〔思考（未保存）〕"),
 "v_think":  ("〔思考 {n} 字〕", "[thinking, {n} chars]", "〔思考 {n} 文字〕"),
 "v_tool":   ("〔工具 {n}〕", "[tool: {n}]", "〔ツール {n}〕"),
 "v_result": ("〔工具結果 {n} 字〕", "[tool result, {n} chars]", "〔ツール結果 {n} 文字〕"),
 "v_unknown":("〔? {k} 區塊〕", "[? {k} block]", "〔? {k} ブロック〕"),
 "v_title":  ("{n}  —  {c} 則  ·  j/k 捲動  g/G 頭尾  e 匯出  q 返回",
               "{n}  —  {c} messages  ·  j/k scroll  g/G ends  e export  q back",
               "{n}  —  {c} 件  ·  j/k スクロール  g/G 先頭末尾  e 書き出し  q 戻る"),
 "v_empty":  ("（這條 transcript 沒有可顯示的對話）", "(no displayable messages)",
               "（表示できるメッセージがありません）"),
 "v_nosess": ("請把游標移到一條 session 上", "Put the cursor on a session",
               "session 行にカーソルを合わせてください"),
 "ex_in":    ("匯出到: ", "Export to: ", "書き出し先: "),
 "ex_from":  ("transcript", "transcript", "transcript"),
 "ex_ok":    ("已匯出 {n} 則到 {p}", "Exported {n} messages to {p}",
               "{n} 件を {p} に書き出しました"),
 "ex_fail":  ("匯出失敗：{e}", "Export failed: {e}", "書き出し失敗：{e}"),
 "ex_exists":("⛔ 檔案已存在，換個名字：{p}", "⛔ File exists, pick another name: {p}",
               "⛔ ファイルが既に存在します：{p}"),
 "nd_in":    ("新 session 的目錄: ", "New session in: ", "新しい session のディレクトリ: "),
 "in_keys":  ("   Enter 確定   Esc 取消", "   Enter confirm   Esc cancel",
               "   Enter 確定   Esc 取消"),
 "nd_keys":  ("   Tab 換候選   Enter 開始   Esc 取消",
               "   Tab next   Enter start   Esc cancel",
               "   Tab 候補   Enter 開始   Esc 取消"),
 "nd_bad":   ("⛔ 不是目錄：{p}", "⛔ Not a directory: {p}", "⛔ ディレクトリではありません：{p}"),
 "nd_empty": ("⛔ 沒有輸入目錄", "⛔ No directory given", "⛔ ディレクトリが未入力です"),
 "days_in": ("cleanupPeriodDays（天，最小 1，Enter 確認 / Esc 取消）: ",
             "cleanupPeriodDays (days, min 1, Enter=ok / Esc=cancel): ",
             "cleanupPeriodDays（日、最小 1、Enter 確定 / Esc 取消）: "),
 "rescan":  ("已重新掃描", "Rescanned", "再スキャンしました"),
 "cleared": ("已清除選取", "Selection cleared", "選択を解除しました"),
 "grouped": ("分組檢視", "Grouped view", "グループ表示"),
 "flat":    ("平面檢視", "Flat view", "フラット表示"),
 "langset": ("介面語言：{v}", "Language: {v}", "表示言語：{v}"),
 "copied":  ("已複製 {u} 到剪貼簿（OSC 52）", "Copied {u} to clipboard (OSC 52)",
             "{u} をクリップボードにコピーしました（OSC 52）"),
 "d_confirm": ("⚠ 將刪除：{names}（共 {p} 個路徑{h}）{a} —— 可從 ~/.claude/.trash 還原 —— 再按一次 d 確認",
               "⚠ Will delete: {names} ({p} paths{h}){a} — restorable from ~/.claude/.trash — press d again to confirm",
               "⚠ 削除対象：{names}（{p} パス{h}）{a} —— ~/.claude/.trash から復元可 —— もう一度 d で確定"),
 "d_morep": ("   …還有 {n} 個路徑", "   …and {n} more paths", "   …他 {n} パス"),
 "d_more":   (" …等 {n} 個", " …and {n} total", " …他 計{n}件"),
 "d_hist":   (" + history {n} 行", " + {n} history lines", " + history {n} 行"),
 "d_alive":  ("，{n} 個執行中會略過", ", skipping {n} running", "、実行中 {n} 件はスキップ"),
 "d_allrun": ("⚠ 選取的 session 全部都在執行中，無可刪除的。先按 K 停止。",
               "⚠ All selected sessions are running; nothing to delete. Press K to stop them first.",
               "⚠ 選択したセッションはすべて実行中です。まず K で停止してください。"),
 "d_done":   ("已刪除 {n} 個 session、{p} 個路徑", "Deleted {n} session(s), {p} paths",
               "{n} 件のセッション（{p} パス）を削除しました"),
 "d_hdone":  ("history.jsonl {n} 行", "{n} history lines", "history.jsonl {n} 行"),
 "d_skip":   ("略過執行中 {n} 個", "skipped {n} running", "実行中 {n} 件をスキップ"),
 "d_fail":   ("⚠ 失敗 {n} 個：{e}", "⚠ {n} failed: {e}", "⚠ {n} 件失敗：{e}"),
 "k_self":   ("⛔ 這是你正在使用的 session，拒絕終止", "⛔ This is the session you are using — refusing to stop it",
               "⛔ 使用中のセッションのため停止しません"),
 "k_busy":   ("⚠ pid {p} 正在執行中（busy），終止會中斷當前回合 —— 再按一次 K 確認",
               "⚠ pid {p} is busy; stopping interrupts the current turn — press K again to confirm",
               "⚠ pid {p} は実行中です。停止すると現在のターンが中断されます —— もう一度 K で確定"),
 "k_none":   ("此 session 沒有執行中的程序", "This session has no running process", "実行中のプロセスはありません"),
 "k_isjob":  ("這是 job 不是程序 —— 請按 R 清除", "That is a job, not a process — press R to clean it",
               "これは job です —— R で整理してください"),
 "k_stop":   ("claude stop {j} 完成 —— 對話保留，可用 claude attach {j} 接回",
               "claude stop {j} done — conversation kept; reattach with claude attach {j}",
               "claude stop {j} 完了 —— 会話は保持、claude attach {j} で再接続可"),
 "k_kill":   ("已送出 SIGTERM 給 pid {p}（互動 session 無 job，無法用 claude stop）",
               "Sent SIGTERM to pid {p} (interactive sessions have no job, so claude stop can't be used)",
               "pid {p} に SIGTERM を送信（対話セッションは job がないため claude stop 不可）"),
 "k_failed": ("claude stop 失敗：{e}", "claude stop failed: {e}", "claude stop 失敗：{e}"),
 "r_nojob":  ("此 session 沒有 job（已 rm 或非背景 session）",
               "This session has no job (already removed, or not a background session)",
               "この session に job はありません（rm 済みか非バックグラウンド）"),
 "r_running":("⚠ job 仍在執行中 —— 請先按 K 停止，再按 R 清除 job",
               "⚠ job still running — press K to stop it first, then R",
               "⚠ job は実行中です —— まず K で停止してから R"),
 "r_confirm":("⚠ 將清除 {n} 個 job（對話保留）{w} —— 再按一次 R 確認",
               "⚠ Will remove {n} job(s) (conversations kept){w} — press R again to confirm",
               "⚠ {n} 件の job を削除します（会話は保持）{w} —— もう一度 R で確定"),
 "r_wt":     ("，並刪除 {n} 個 worktree：{p}", ", and delete {n} worktree(s): {p}",
               "、worktree {n} 件も削除：{p}"),
 "r_done":   ("已清除 {n} 個 job", "Removed {n} job(s)", "{n} 件の job を削除しました"),
 "r_fail":   ("；{n} 個失敗：{e}", "; {n} failed: {e}", "；{n} 件失敗：{e}"),
 "r_ok":     ("claude rm {j} 完成 —— job 已清除，對話保留",
               "claude rm {j} done — job removed, conversation kept",
               "claude rm {j} 完了 —— job 削除、会話は保持"),
 "o_busy":   ("⛔ 這條互動 session 正被 pid {p} 使用中 —— 硬接會讓兩個程序寫同一個檔。請回到那個終端機，或改用 --fork-session。",
               "⛔ This interactive session is in use by pid {p} — attaching would make two processes write the same file. Go back to that terminal, or use --fork-session.",
               "⛔ この対話セッションは pid {p} が使用中です —— 二重書き込みになります。その端末に戻るか --fork-session を使ってください。"),
 "o_nojob":  ("⛔ 執行中但找不到 job（pid {p}），無法接管", "⛔ Running but no job found (pid {p}) — cannot attach",
               "⛔ 実行中ですが job が見つかりません（pid {p}）"),
 "o_back":   ("已從 {w} 返回", "Returned from {w}", "{w} から戻りました"),
 "o_new":    ("新 session", "new session", "新規セッション"),
 "o_nosave": ("（未保留）", " (not saved)", "（保存なし）"),
 "o_fail":   ("啟動失敗: {e}", "launch failed: {e}", "起動失敗: {e}"),
 "ret_over": ("已逾期 {n} 天，下次啟動 Claude Code 時會被清除{tag}",
              "{n} days overdue — will be cleared next time Claude Code starts{tag}",
              "{n} 日超過 —— 次回 Claude Code 起動時に削除されます{tag}"),
 "ret_left": ("{n} 天後（保留期 {d} 天{tag}，自最後修改起算）",
              "in {n} days (retention {d}d{tag}, from last modification)",
              "{n} 日後（保持 {d} 日{tag}、最終更新から）"),
 "ret_dflt": ("（預設值）", " (default)", "（既定値）"),
 "why_nosid":("state.json 缺少 sessionId", "state.json has no sessionId", "state.json に sessionId がありません"),
 "why_gone": ("對應的 session 已不存在（{u}）", "its session no longer exists ({u})", "対応する session が存在しません（{u}）"),
 "why_init": ("ppid=1（已被 init 收養）", "ppid=1 (reparented to init)", "ppid=1（init に引き取られた）"),
 "why_tty":  ("tty {v} 已無登入", "tty {v} has no login", "tty {v} にログインなし"),
 "why_notty":("無 tty", "no tty", "tty なし"),
 "grp":      ("{n} 個 session", "{n} session(s)", "{n} セッション"),
 "grp_live": ("   執行中 {n}", "   {n} running", "   実行中 {n}"),
 # 詳情面板
 "d_uuid": ("UUID", "UUID", "UUID"), "d_name": ("名稱", "Name", "名前"),
 "d_byuser": ("  (使用者命名)", "  (user-named)", "  (ユーザー命名)"),
 "d_byai": ("  (AI 生成)", "  (AI-generated)", "  (AI 生成)"),
 "d_cwd": ("cwd", "cwd", "cwd"), "d_proj": ("project", "project", "project"),
 "d_branch": ("分支/版本", "Branch/ver", "ブランチ/版"),
 "d_entry": ("來源", "Source", "ソース"), "d_bg": ("  背景 session", "  background session", "  バックグラウンド"),
 "d_sizemsg": ("大小/訊息", "Size/msgs", "サイズ/件数"),
 "d_msgs_u": ("則", "msgs", "件"),
 "d_last": ("最後活動", "Last seen", "最終活動"),
 "d_autodel": ("自動刪除", "Auto-delete", "自動削除"),
 "d_running": ("執行中", "Running", "実行中"), "d_no": ("否", "no", "いいえ"),
 "d_first": ("首個 prompt", "First prompt", "最初の prompt"),
 "d_lastp": ("最後 prompt", "Last prompt", "最後の prompt"),
 "d_willdel": ("刪除會移除 {n} 個路徑", "Deleting removes {n} paths", "削除で {n} パスが対象"),
 "d_jobsec": ("── job ──────────────", "── job ──────────────", "── job ──────────────"),
 "d_jobid": ("job id", "job id", "job id"), "d_state": ("狀態", "State", "状態"),
 "d_created": ("建立", "Created", "作成"), "d_size": ("大小", "Size", "サイズ"),
 "d_wt": ("worktree", "worktree", "worktree"), "d_none": ("（無）", "(none)", "（なし）"),
 "d_wtwarn": ("   ⚠ R 會一併刪除", "   ⚠ R deletes this too", "   ⚠ R で一緒に削除されます"),
 "d_intent": ("指令", "Prompt", "指示"),
 "d_pressr": ("按 R 清 job（對話不受影響）", "Press R to remove the job (conversation unaffected)",
              "R で job を削除（会話は影響なし）"),
 "d_p_title": ("project", "project", "project"),
 "d_nsess": ("session 數", "Sessions", "session 数"),
 "d_span": ("活動區間", "Activity", "活動期間"),
 "d_conf": ("設定條目", "Config entry", "設定項目"),
 "d_conf_y": ("有（信任狀態、allowedTools）", "yes (trust, allowedTools)",
               "あり（信頼・allowedTools）"),
 "d_slist": ("底下的 session：", "Sessions in it:", "含まれる session："),
 "d_soon_n": ("{n} 條將於 7 天內自動刪除", "{n} expiring within 7 days",
               "{n} 件が 7 日以内に自動削除"),
 "d_pid": ("pid", "pid", "pid"), "d_ppid": ("父程序", "Parent", "親プロセス"),
 "d_tty": ("tty", "tty", "tty"), "d_why": ("判定理由", "Why", "判定理由"),
 "d_cmd": ("指令列", "Command", "コマンド"),
 "d_sid": ("sessionId", "sessionId", "sessionId"),
 "d_dir": ("目錄", "Directory", "ディレクトリ"),
 "d_mem": ("memory/", "memory/", "memory/"),
 "d_more": ("  …還有 {n} 條", "  …and {n} more", "  …他 {n} 件"),
 "d_o_proc": ("殘留程序", "Leftover process", "残留プロセス"),
 "d_o_job": ("孤兒 job", "Orphan job", "孤児 job"),
 "d_pressk": ("按 K 終止這個程序（送 SIGTERM）",
               "Press K to terminate this process (SIGTERM)",
               "K でこのプロセスを終了（SIGTERM）"),
 "d_keys2": ("PgUp/PgDn 捲動   q 關閉", "PgUp/PgDn scroll   q close",
              "PgUp/PgDn スクロール   q 閉じる"),
 "d_keys":  ("j/k 選路徑   PgUp/PgDn 捲動   Enter 開啟   q 關閉",
              "j/k pick path   PgUp/PgDn scroll   Enter open   q close",
              "j/k パス選択   PgUp/PgDn スクロール   Enter 開く   q 閉じる"),
 # 回收桶
 "tr_empty": ("回收桶是空的", "Trash is empty", "ゴミ箱は空です"),
 "tr_nomani": ("(無 manifest)", "(no manifest)", "(manifest なし)"),
 "tr_items": ("{n} 條", "{n} item(s)", "{n} 件"),
 "tr_hist": ("   history {n} 行", "   {n} history lines", "   history {n} 行"),
 "tr_how": ("還原：./claude-sessions.py --restore <目錄名>",
            "Restore: ./claude-sessions.py --restore <dir>",
            "復元：./claude-sessions.py --restore <ディレクトリ名>"),
 "tr_bad":   ("⛔ --restore 只接受回收桶裡的目錄「名稱」，不是路徑：{p}\n"
              "   請用 --trash 看有哪些名稱（形如 20260818-181547）",
               "⛔ --restore takes the NAME of a trash directory, not a path: {p}\n"
               "   Run --trash to see the names (they look like 20260818-181547)",
               "⛔ --restore はゴミ箱ディレクトリの「名前」のみ受け付けます（パス不可）：{p}\n"
               "   --trash で名前を確認してください（例：20260818-181547）"),
 "tr_notfound": ("找不到 {p}", "not found: {p}", "見つかりません: {p}"),
 "tr_skip": ("  略過（原位已存在）: {r}", "  skipped (already exists): {r}", "  スキップ（既存）: {r}"),
 "tr_back": ("  還原 {r}", "  restored {r}", "  復元 {r}"),
 "tr_hback": ("  併回 history.jsonl {n} 行", "  merged {n} lines back into history.jsonl",
              "  history.jsonl に {n} 行を復元"),
 "tr_done": ("完成：還原 {n} 個路徑。回收桶目錄保留在 {p}，確認無誤後可自行刪除。",
             "Done: {n} paths restored. Trash dir kept at {p}; delete it yourself once verified.",
             "完了：{n} パスを復元。ゴミ箱 {p} は残してあります。確認後に削除してください。"),
 # 其他
 "kill_fail": ("終止失敗: {e}", "stop failed: {e}", "停止失敗: {e}"),
 "set_ok": ("已設定 cleanupPeriodDays = {n} 天（備份於 settings.json.bak），下次啟動 Claude Code 生效",
            "Set cleanupPeriodDays = {n} days (backup at settings.json.bak); effective next start",
            "cleanupPeriodDays = {n} 日に設定（settings.json.bak にバックアップ）、次回起動から有効"),
 "set_fail": ("設定失敗: {e}", "failed to save: {e}", "設定失敗: {e}"),
 "sep":     ("、", ", ", "、"),
 "h_desc":  ("Claude Code session TUI 管理工具", "Claude Code session manager (TUI)",
             "Claude Code セッション管理ツール（TUI）"),
 "h_list":  ("非互動列出所有 session", "list all sessions non-interactively", "全セッションを一覧表示"),
 "h_orph":  ("只列殘留程序與孤兒 job", "list leftover processes and orphan jobs", "残留プロセスと孤児 job のみ"),
 "h_json":  ("以 JSON 輸出", "output as JSON", "JSON で出力"),
 "h_cwd":   ("只列 cwd 含此字串的 session", "only sessions whose cwd contains this", "cwd にこの文字列を含むもののみ"),
 "h_entry": ("只列此 entrypoint（cli / claude-vscode / sdk-cli）",
             "only this entrypoint (cli / claude-vscode / sdk-cli)",
             "この entrypoint のみ（cli / claude-vscode / sdk-cli）"),
 "h_lang":  ("介面語言，只影響本次執行；auto = 清除已存偏好。要永久改請在 TUI 按 L",
             "interface language, this run only; auto = clear saved preference. Press L in the TUI to make it stick",
             "表示言語（今回のみ）。auto = 保存済みの設定を消去。恒久的な変更は TUI の L キー"),
 "themeset": ("主題：{v}", "Theme: {v}", "テーマ：{v}"),
 "h_theme":  ("配色主題（只影響本次執行）；list = 列出全部。要永久改請在 TUI 按 T",
              "color theme (this run only); list = show all. Press T in the TUI to make it stick",
              "配色テーマ（今回のみ）。list = 一覧表示。恒久的な変更は TUI の T キー"),
 "themes":   ("可用主題：", "Available themes: ", "利用可能なテーマ："),
 "lang_auto": ("已清除語言偏好，回到自動偵測：{v}", "Cleared saved language; auto-detecting: {v}",
               "言語設定を消去し自動判定に戻しました：{v}"),
 "h_trash": ("列出回收桶內容", "list trash contents", "ゴミ箱の内容を表示"),
 "h_rest":  ("從回收桶還原某次刪除", "restore one deletion from trash", "ゴミ箱から復元"),
 "h_days":  ("設定 settings.json 的 cleanupPeriodDays（最小 1）後結束",
             "set cleanupPeriodDays in settings.json (min 1) and exit",
             "settings.json の cleanupPeriodDays を設定して終了（最小 1）"),
 "h_kw":    ("關鍵字", "KEYWORD", "キーワード"),
 "h_src":   ("來源", "SOURCE", "ソース"),
 "h_dir":   ("目錄名", "DIR", "ディレクトリ名"),
 "days_ok": ("已設定 cleanupPeriodDays = {n} 天（約 {y} 年），備份於 settings.json.bak",
             "Set cleanupPeriodDays = {n} days (~{y} years); backup at settings.json.bak",
             "cleanupPeriodDays = {n} 日（約 {y} 年）に設定、settings.json.bak にバックアップ"),
 "noorph":  ("沒有殘留的 claude 程序（全部都掛在活著的登入下）",
             "No leftover claude processes (all attached to live logins)",
             "残留 claude プロセスはありません"),
}


def detect_lang():
    for v in (os.environ.get("LC_ALL"), os.environ.get("LC_MESSAGES"), os.environ.get("LANG")):
        if not v:
            continue
        v = v.lower()
        if v.startswith("zh"): return "zh"
        if v.startswith("ja"): return "ja"
        if v[:2].isalpha(): return "en"
    return "en"


def load_lang():
    try:
        v = json.loads(CONFIG.read_text(encoding="utf-8")).get("lang")
        if v in LANGS:
            return v
    except Exception:
        pass
    return detect_lang()


NO_PERSIST = bool(os.environ.get("CLAUDE_SESSIONS_NO_PERSIST"))


def save_lang(v):
    if NO_PERSIST:
        return                                # 遠端測試時不要動到使用者偏好
    try:
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        d = {}
        if CONFIG.exists():
            try: d = json.loads(CONFIG.read_text(encoding="utf-8"))
            except ValueError: d = {}
        d["lang"] = v
        CONFIG.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass                                  # 存不了就算了，不影響使用


LANG = "zh"


def t(key, **kw):
    row = STR.get(key)
    if not row:
        return key
    s = row[LANGS.index(LANG)]
    return s.format(**kw) if kw else s



# ───────────────────────── 主題 ─────────────────────────
# 每個主題給六個語意角色上色（xterm-256 索引）：
#   bg 整體背景 · bar 上下面板 · sel 游標列 · dim 次要文字 · run 執行中● · bgm 背景▪ · job ⚙
# 主題必須連背景一起指定：只給前景的話，淺色主題的深色文字套在深色終端機上會看不見。
# "default" 不指定任何顏色，完全用終端機自己的配色（透明）。
# 終端機不足 256 色時自動退回不上色。
THEMES = {
    "default":         None,          # 完全不上色，用終端機自己的配色
    # ncurses 的經典外觀：白字黑底 + 基本 8 色。只用索引 0–7，8 色終端機也能跑。
    "ncurses":         {"head": 6, "bg": 0,   "fg": 7,   "bar_fg": 0,  "bar_bg": 7,
                        "sel_bg": 4, "dim": 8, "run": 2,  "bgm": 6,  "job": 3},
    "solarized-dark":  {"head": 33, "bg": 234, "fg": 250, "bar_fg": 234, "bar_bg": 33,  "sel_bg": 239,
                        "dim": 245, "run": 100, "bgm": 33,  "job": 136},
    "solarized-light": {"head": 25, "bg": 230, "fg": 23,  "bar_fg": 230, "bar_bg": 33,  "sel_bg": 25, "sel_fg": 230,
                        "dim": 30, "run": 100, "bgm": 33,  "job": 136},
    "gruvbox":         {"head": 172, "bg": 235, "fg": 223, "bar_fg": 235, "bar_bg": 172, "sel_bg": 241,
                        "dim": 245, "run": 106, "bgm": 72,  "job": 172},
    "nord":            {"head": 110, "bg": 236, "fg": 253, "bar_fg": 236, "bar_bg": 110, "sel_bg": 60,
                        "dim": 145, "run": 108, "bgm": 110, "job": 222},
    "dracula":         {"head": 141, "bg": 235, "fg": 231, "bar_fg": 236, "bar_bg": 141, "sel_bg": 61,
                        "dim": 105,  "run": 84,  "bgm": 141, "job": 228},
    "one-dark":        {"head": 75, "bg": 236, "fg": 152, "bar_fg": 236, "bar_bg": 75,  "sel_bg": 59,
                        "dim": 145, "run": 114, "bgm": 75,  "job": 180},
    "monokai":         {"head": 148, "bg": 235, "fg": 231, "bar_fg": 235, "bar_bg": 197, "sel_bg": 241,
                        "dim": 245,  "run": 148, "bgm": 197, "job": 186},
}
THEME_NAMES = tuple(THEMES)
THEME = "ncurses"                # 預設主題（ncurses 經典外觀：白字黑底 + 基本 8 色）

P_BAR, P_SEL, P_DIM, P_RUN, P_BGM, P_JOB, P_BASE, P_HEAD = 1, 2, 3, 4, 5, 6, 7, 8
_COLOR_OK = False


def theme_of(name):
    """取主題並補齊選填欄位。**唯一**一處決定「沒指定 sel_fg 時用什麼」——
    init_theme() 與對比檢查都從這裡拿，不要各自寫一次預設值。"""
    th = THEMES.get(name)
    if th is None:
        return None
    th = dict(th)
    th.setdefault("sel_fg", th["fg"])        # 游標列前景；淺色主題會另外指定成反白
    return th


def init_theme():
    """建立色對。終端機不支援或主題為 default 時，全部退回終端機預設（透明）。"""
    global _COLOR_OK
    _COLOR_OK = False
    try:
        curses.start_color()
        curses.use_default_colors()
    except curses.error:
        return
    th = theme_of(THEME)
    need = max(v for v in th.values() if isinstance(v, int)) if th else 0
    if not th or curses.COLORS <= need:      # 只在色數真的不夠時才退回
        for pid in (P_BAR, P_SEL, P_DIM, P_RUN, P_BGM, P_JOB, P_BASE, P_HEAD):
            try: curses.init_pair(pid, -1, -1)
            except curses.error: pass
        return
    bg = th["bg"]                            # 主題自己的背景，不再沿用終端機的
    pairs = {P_BASE: (th["fg"], bg), P_BAR: (th["bar_fg"], th["bar_bg"]),
             P_SEL: (th["sel_fg"], th["sel_bg"]), P_DIM: (th["dim"], bg),
             P_RUN: (th["run"], bg), P_BGM: (th["bgm"], bg), P_JOB: (th["job"], bg),
             P_HEAD: (th["head"], bg)}        # 表頭專用色：在該主題背景上一定夠亮
    try:
        for pid, (f, b) in pairs.items():
            curses.init_pair(pid, f, b)
        _COLOR_OK = True
    except curses.error:
        pass


def cp(pid):
    """取色對屬性；未啟用主題時回 0（不上色）。"""
    return curses.color_pair(pid) if _COLOR_OK else 0


def load_theme():
    try:
        v = json.loads(CONFIG.read_text(encoding="utf-8")).get("theme")
        if v in THEMES:
            return v
    except Exception:
        pass
    return "ncurses"


def save_theme(v):
    if NO_PERSIST:
        return
    try:
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        d = {}
        if CONFIG.exists():
            try: d = json.loads(CONFIG.read_text(encoding="utf-8"))
            except ValueError: d = {}
        d["theme"] = v
        CONFIG.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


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
            return True, t("r_ok", j=job_id)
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


def dwrap(text, width):
    """按顯示寬度換行（不是 len）。給覆蓋層裡的長句用——直接塞會被 fit() 截掉尾巴，
    而那些句子正是在講「會刪掉什麼」，截不得。"""
    out, buf, w = [], [], 0
    for word in text.split(" "):
        piece = (" " if buf else "") + word
        for ch in piece:
            cw = 2 if unicodedata.east_asian_width(ch) in "WF" else 1
            if w + cw > width and buf:            # 放不下就斷行
                out.append("".join(buf))
                buf, w = [], 0
                if ch == " ":                     # 行首不留斷開處的空白
                    continue
            buf.append(ch)
            w += cw
    if buf:
        out.append("".join(buf))
    return out or [""]


def rfit(s, width):
    """右對齊到指定「顯示寬度」。

    f-string 的 :>N 是按 len() 補的，而 CJK 是雙寬——'3時間前' len=4、dwidth=7，
    :>10 會多補 3 欄。中文剛好每個相對時間都是兩個 CJK 字所以列與列碰巧齊，
    日文的「10秒前」(6) 與「3時間前」(7) 一混就露餡。
    """
    s = str(s)
    over = dwidth(s) - width
    if over > 0:
        s = fit(s, width).rstrip()
    return " " * max(0, width - dwidth(s)) + s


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
    for lim, div, key in ((60, 1, "ago_s"), (3600, 60, "ago_m"),
                          (86400, 3600, "ago_h"), (2592000, 86400, "ago_d")):
        if d < lim:
            return t(key, n=int(d // div))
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
    tag = "" if explicit else t("ret_dflt")
    if left < 0:
        return t("ret_over", n=-left, tag=tag)
    return t("ret_left", n=left, d=days, tag=tag)


# entrypoint 原值有的很長（claude-vscode），清單塞不下也沒必要塞：
# 這裡只做「哪裡開的」這個區分，完整值在 `i` 的詳細面板裡。
SRC_SHORT = {"cli": "cli", "sdk-cli": "sdk", "claude-vscode": "vscode"}


def src_label(r):
    """來源欄的短標籤。未知值原樣帶出（截斷），不硬塞進已知分類。"""
    e = r.get("entry") or ""
    return SRC_SHORT.get(e, e or "-")


def display_name(s):
    """Claude 給的名稱：使用者命名 > AI 生成標題 > 首個 prompt。"""
    return s["custom"] or s["ai"] or (s["first"][:40] if s["first"] else t("notitle"))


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
def ps_snapshot():
    """全系統程序快照 [{pid, ppid, tty, cmd}]，Linux 與 macOS 共用。

    不讀 /proc —— macOS 沒有這個檔案系統。`ps -Ao pid=,ppid=,tty=,command=`
    兩邊都支援，而且 tty 欄位與 `who` 的第二欄格式一致，可直接字串比對：
        Linux  ps: pts/5    who: pts/5     無 tty 時 ps 顯示 "?"
        macOS  ps: ttys006  who: ttys006   無 tty 時 ps 顯示 "??"
    強制 LC_ALL=C：ps 的部分欄位會隨 locale 變成本地化格式。
    """
    try:
        r = subprocess.run(["ps", "-Ao", "pid=,ppid=,tty=,command="],
                           capture_output=True, text=True, timeout=20,
                           env={**os.environ, "LC_ALL": "C"})
    except Exception:
        return []
    out = []
    for line in r.stdout.splitlines():
        f = line.split(None, 3)
        if len(f) < 4 or not f[0].isdigit():
            continue
        out.append({"pid": int(f[0]), "ppid": int(f[1]),
                    "tty": "" if f[2] in ("?", "??", "-") else f[2], "cmd": f[3]})
    return out


def ancestors(snap=None):
    """自己與所有祖先 pid —— 用來排除誤判（本工具自己的 argv 就含 uuid）。"""
    by_pid = {p["pid"]: p["ppid"] for p in (snap if snap is not None else ps_snapshot())}
    pids, pid = set(), os.getpid()
    while pid and pid != 1 and pid not in pids:
        pids.add(pid)
        pid = by_pid.get(pid, 0)
    return pids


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
        why = t("why_nosid") if not sid else t("why_gone", u=sid[:8])
        out.append({**j, "type": "job", "why": why})
    return out


def encode_project(cwd):
    """cwd → `~/.claude/projects/` 底下的目錄名。

    所有非英數字元都變成 `-`，所以這個映射是**不可逆**的：
    `/home/liuken/LiuKen/日文` 與 `/home/liuken/LiuKen/--` 會編成同一個名字。
    要反查只能從 `~/.claude.json` 的 projects 鍵逐一編碼比對，撞名時不猜。
    """
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def project_cwds():
    """目錄名 → cwd。只取 `~/.claude.json` 裡 projects 的**鍵**。

    值不碰也不留：那底下的 `mcpServers` 可能帶 env 機密，
    不該被複製到回收桶或訊息裡。
    """
    try:
        data = json.loads((pathlib.Path.home() / ".claude.json").read_text(encoding="utf-8"))
    except Exception:
        return {}
    hit = {}
    for cwd in data.get("projects", {}):
        hit.setdefault(encode_project(cwd), []).append(cwd)
    return {k: v[0] for k, v in hit.items() if len(v) == 1}


def orphans():
    """SSH 斷線殘留：ppid 已成 1、或 tty 已無登入、或完全沒有 tty。"""
    try:
        live_tty = {l.split()[1] for l in subprocess.run(
            ["who"], capture_output=True, text=True, timeout=20,
            env={**os.environ, "LC_ALL": "C"}).stdout.splitlines() if len(l.split()) > 1}
    except Exception:
        live_tty = set()
    # 有 job 在管的背景 agent 本來就沒有 tty，不能算殘留；用 jobs/ 登記的 sessionId 精確排除。
    managed = {j["sessionId"] for j in scan_jobs()[1] if j["sessionId"]}
    snap = ps_snapshot()
    alive_pids = {pr["pid"] for pr in snap}
    skip, found = ancestors(snap), []
    for pr in snap:
        if pr["pid"] in skip or "claude" not in pr["cmd"]:
            continue
        if any(x in pr["cmd"] for x in ("bg-pty-host", "bg-spare", "daemon run",
                                        "Claude.app", ".vscode/extensions",
                                        "claude-sessions.py")):
            continue                            # 基礎設施程序與本工具自己
        if any(sid in pr["cmd"] for sid in managed):
            continue                            # 有 job 在管的背景 agent
        why = []
        if pr["ppid"] == 1:
            why.append(t("why_init"))
        if pr["tty"] and pr["tty"] not in live_tty:
            why.append(t("why_tty", v=pr["tty"]))
        # 「沒有 tty」單獨不成立：macOS 上任何由 GUI 託管的 claude
        # （VS Code extension、Claude.app）本來就沒有 tty，但父程序還活著、
        # 有人在管它。只有在「沒有 tty 且父程序也不在了」才算殘留。
        if not pr["tty"] and pr["ppid"] not in alive_pids:
            why.append(t("why_notty"))
        if why:
            found.append({**pr, "why": t("sep").join(why), "type": "proc"})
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
    # 一個 slug 對應**兩個**檔案。binary 裡的產生函式是：
    #     function KOr(e){ return [`${e}.md`, `${e}.workshop.md`] }
    # 先前只刪 `.md`，`.workshop.md` 會留成孤兒。
    d = plan_dir(s["cwd"])
    return [f for f in (d / f"{slug}.md", d / f"{slug}.workshop.md") if f.exists()]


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


def delete_many(targets, others=None, dest=None):
    """刪除多個 session。執行中者略過而非中止整批。

    回傳 (成功筆數, 移除路徑數, history 行數, 略過的, 失敗的[(row, 例外)])
    """
    ok, removed, skipped, errors, done = 0, 0, [], [], []
    dest, manifest = dest or trash_dir(), []
    # 判斷「plan 還有沒有別的 session 在用」時，要把**這一批也會被刪的**排除掉。
    # 否則批次刪掉共用同一 slug 的兩條時，兩邊會互相把對方算成「還在用」，
    # 結果兩個擁有者都沒了、plan 檔卻留成孤兒。執行中被略過的那些仍算存活。
    doomed = {r["uuid"] for r in targets if not r.get("pid")}
    others = [o for o in (others or []) if o["uuid"] not in doomed]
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
                return "stop", t("k_stop", j=jid)
            return "failed", t("k_failed", e=(r.stderr or r.stdout).strip()[:70])
        except Exception as e:
            return "failed", t("k_failed", e=e)
    os.kill(row["pid"], 15)
    return "kill", t("k_kill", p=row["pid"])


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
    # 欄寬：4 + 10 + (33+1) + (22+1) + (7+1) + 8 + 10 = 97，與下面的分隔線一致。
    # 數值欄用 rfit() 右對齊（dwidth），不能用 :>N（那是 len）。
    # 每個 fit() 後面都跟一個無條件的空白：fit() 會回滿指定寬度，
    # 欄位填滿時沒有分隔字元就會跟下一欄黏在一起（這個坑踩過七次）。
    print(f"{fit('', 4)}{fit(t('c_sess'), 10)}{fit(t('c_name'), 33)} {fit(t('c_proj'), 22)} "
          f"{fit(t('c_src'), 7)} {rfit(t('c_size'), 8)}{rfit(t('c_last'), 10)}")
    print("─" * 97)
    for r in rows:
        mark = ("●" if r["pid"] else " ") + ("▪" if r["kind"] == "bg" else " ") \
               + ("⚙" if r.get("job") else " ")
        print(f"{fit(mark, 3)} {r['uuid'][:8]:<10}{fit(display_name(r), 33)} "
              f"{fit(pathlib.Path(r['cwd']).name if r['cwd'] else r['proj'].name, 22)} "
              f"{fit(src_label(r), 7)} "
              f"{rfit(str(r['size'] // 1024) + 'K', 8)}{rfit(ago(r['mtime']), 10)}")
    days, explicit = read_cleanup_days()
    soon = [r for r in rows if days_left(r["mtime"], days) <= 7]
    print("\n" + t("sum", n=len(rows), p=len({r["cwd"] for r in rows}),
                    r=sum(1 for r in rows if r["pid"])))
    print(t("retain", d=days) + ("" if explicit else t("default_v"))
          + (t("soon_cli", n=len(soon)) if soon else ""))


def trash_name_ok(name):
    """回收桶的目錄名檢查。不是防惡意輸入，是防手滑：

    `TRASH / name` 在 name 為絕對路徑時，pathlib 會把整段路徑取代掉
    （`Path("/a/b") / "/Users/x"` → `/Users/x`），於是還原迴圈會拿家目錄當來源，
    把使用者的檔案一個一個搬進 ~/.claude。實際發生過。
    """
    if pathlib.Path(name).is_absolute() or os.sep in name or name in ("", ".", ".."):
        return False
    try:                                  # 符號連結、`..` 之類仍可能跑出去
        (TRASH / name).resolve().relative_to(TRASH.resolve())
    except ValueError:
        return False
    return True


def scan_trash():
    """回收桶的內容，供 CLI 與 TUI 共用。manifest 壞掉或沒有也照樣列出來——
    那種批次通常來自舊版或中斷的刪除，使用者更需要看到它存在。"""
    out = []
    if not TRASH.is_dir():
        return out
    for d in sorted(TRASH.iterdir(), reverse=True):
        if not d.is_dir():
            continue
        try:
            man = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        except Exception:
            man = {}
        files = [f for f in d.rglob("*") if f.is_file()]
        out.append({"name": d.name, "path": d, "when": man.get("when", ""),
                    "sessions": man.get("sessions", []),
                    "history": man.get("history_lines", 0),
                    "manifest": bool(man), "files": len(files),
                    "size": sum(f.stat().st_size for f in files),
                    "mtime": d.stat().st_mtime})
    return out


def restore_batch(name, log=None):
    """把某次刪除的內容搬回原位，並把 history 行併回去。

    回傳 (成功搬回, 略過, history 併回行數)。`log` 給 CLI 印每一筆用。
    """
    d = TRASH / name
    back, skip = 0, 0
    for src in sorted(d.rglob("*")):
        if not src.is_file() or src.parent == d:
            continue                                   # manifest / history 備份不還原到原位
        rel = src.relative_to(d)
        dst = CLAUDE / rel
        if dst.exists():
            skip += 1
            if log: log(t("tr_skip", r=rel))
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        back += 1
        if log: log(t("tr_back", r=rel))
    hb = 0
    hr = d / "history-removed.jsonl"
    if hr.exists() and HIST.exists():
        lines = [l for l in HIST.read_text(encoding="utf-8").splitlines() if l.strip()]
        add = [l for l in hr.read_text(encoding="utf-8").splitlines()
               if l.strip() and l not in lines]
        if add:
            HIST.write_text("\n".join(lines + add) + "\n", encoding="utf-8")
            hb = len(add)
            if log: log(t("tr_hback", n=hb))
    return back, skip, hb


def cli_trash():
    """列出回收桶內容。"""
    if not TRASH.is_dir() or not any(TRASH.iterdir()):
        print(t("tr_empty")); return
    for d in sorted(TRASH.iterdir()):
        mf = d / "manifest.json"
        try:
            man = json.loads(mf.read_text(encoding="utf-8"))
        except Exception:
            print(f"  {d.name}  " + t("tr_nomani")); continue
        print(f"  {d.name}   {man['when']}   " + t("tr_items", n=len(man["sessions"]))
              + (t("tr_hist", n=man["history_lines"]) if man.get("history_lines") else ""))
        for x in man["sessions"]:
            print(f"      {x['uuid'][:8]}  {x['name']}   {x.get('cwd','')}")
    print("\n" + t("tr_how"))


def cli_restore(name):
    """`--restore` 的入口；實際搬移在 restore_batch()，TUI 走同一條。"""
    if not trash_name_ok(name):
        sys.exit(t("tr_bad", p=name))
    d = TRASH / name
    if not d.is_dir():
        sys.exit(t("tr_notfound", p=d))
    back, _, _ = restore_batch(name, log=print)
    print("\n" + t("tr_done", n=back, p=d))


def cli_orphans(items):
    if not items:
        print(t("noorph"))
        return
    for p in items:
        if p.get("type") == "job":
            print(f"job  {p['job']:<12} {p['why']}")
            print(f"      state={p['state']}  {p['size']} bytes  → claude rm {p['job']}")
        else:
            print(f"{t('k_proc')}  {p['pid']:<12} tty={p['tty'] or '?':<8} {p['why']}")
            print(f"      {p['cmd'][:96]}")


# ─────────────────── transcript 檢視與匯出 ───────────────────
# ⚠ 這一段是全工具**唯一**碰 `message` 內部結構的地方。官方明說那個格式
# 「changes between versions」，所以策略是：只認最穩的兩種（純字串、text 區塊），
# 其餘一律**摺疊成一行摘要**而不解析內容；認不得的區塊顯示成 `〔? 型別〕`。
# 格式變了的後果是「顯示變醜」，不是崩潰，也不是靜靜漏掉東西。

# 從 tool_use 的 input 取「最能代表這次呼叫」的那個參數。順序照實測的出現頻率排：
# command 894 次、其餘是各工具的主參數。Write 的 content 很大，所以 file_path 要排在前面。
TOOL_ARG_KEYS = ("command", "file_path", "path", "url", "query", "pattern",
                 "to", "prompt", "description", "summary")


def _one_line(txt, width=150):
    """壓成一行：換行變 ⏎、連續空白收斂，再按顯示寬度截斷。"""
    flat = " ⏎ ".join(x.strip() for x in str(txt).splitlines() if x.strip())
    flat = re.sub(r"\s{2,}", " ", flat).strip()
    return fit(flat, width).rstrip() if dwidth(flat) > width else flat


def _tool_arg(inp):
    """取一個可讀的參數。認不得的 input 就回空字串——那時只顯示工具名。"""
    if not isinstance(inp, dict):
        return _one_line(inp) if inp else ""
    for k in TOOL_ARG_KEYS:
        v = inp.get(k)
        if isinstance(v, str) and v.strip():
            return _one_line(v)
    for k, v in inp.items():                      # 未知工具：退回第一個字串參數
        if not k.startswith("__") and isinstance(v, str) and v.strip():
            return _one_line(v)
    return ""


def _result_text(body):
    """工具結果的可讀預覽。結果可能是字串，也可能是區塊陣列。"""
    if isinstance(body, str):
        return _one_line(body, 110)
    if isinstance(body, list):
        for b in body:
            if isinstance(b, dict) and isinstance(b.get("text"), str) and b["text"].strip():
                return _one_line(b["text"], 110)
    return ""


def _blocks(content):
    """把 message.content 攤成 [(種類, 文字)]。種類：text / fold（摺疊摘要）。"""
    if isinstance(content, str):
        return [("text", content)]
    if not isinstance(content, list):
        return [("fold", t("v_unknown", k=type(content).__name__))]
    out = []
    for b in content:
        if not isinstance(b, dict):
            out.append(("fold", t("v_unknown", k=type(b).__name__)))
            continue
        kind = b.get("type")
        if kind == "text":
            out.append(("text", b.get("text") or ""))
        elif kind == "thinking":
            # 實測本機 754 個 thinking 區塊全部是空字串——內容不落地，只留 signature。
            # 所以不顯示字數（永遠是 0），直接講清楚它沒被存下來。
            body = (b.get("thinking") or "").strip()
            out.append(("fold", t("v_think", n=len(body)) if body else t("v_think0")))
        elif kind == "tool_use":
            arg = _tool_arg(b.get("input"))
            out.append(("fold", t("v_tool", n=b.get("name") or "?")
                        + (f"  {arg}" if arg else "")))
        elif kind == "tool_result":
            body = b.get("content")
            n = len(body if isinstance(body, str) else json.dumps(body, ensure_ascii=False))
            prev = _result_text(body)
            out.append(("fold", t("v_result", n=n) + (f"  {prev}" if prev else "")))
        else:
            out.append(("fold", t("v_unknown", k=kind or "?")))
    return out


def transcript_entries(path):
    """讀 transcript，回傳 [(角色, [(種類, 文字)], 時間戳)]。

    只取 user／assistant；壞行跳過。`isMeta` 是系統注入的訊息（不是你打的），
    標成 meta 讓檢視器能區分——把它混進使用者發言會讓歷史看起來很怪。
    """
    out = []
    try:
        raw = pathlib.Path(path).read_text(encoding="utf-8", errors="replace")
    except Exception:
        return out
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            o = json.loads(line)
        except ValueError:
            continue                              # 壞行不中斷
        ty = o.get("type")
        if ty not in ("user", "assistant"):
            continue
        content = o.get("message", {}).get("content")
        role = "meta" if o.get("isMeta") else ty
        # 工具結果是以 user 身分回填的。照原樣顯示會變成「你說了一堆工具輸出」，
        # 那會讓整份歷史難讀——另外標一種角色。
        if role == "user" and isinstance(content, list) and content and all(
                isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            role = "tool"
        out.append((role, _blocks(content), o.get("timestamp") or ""))
    return out


ROLE_KEY = {"user": "v_user", "assistant": "v_assistant",
            "meta": "v_meta", "tool": "v_toolrole"}


def export_markdown(row, entries):
    """把 entries 轉成 markdown。摺疊的區塊寫成引用行，不會假裝自己有內容。"""
    head = [f"# {display_name(row)}", "",
            f"- session: `{row['uuid']}`",
            f"- cwd: `{row['cwd'] or '-'}`",
            f"- {t('c_src')}: {src_label(row)}",
            f"- {t('d_last')}: {time.strftime('%Y-%m-%d %H:%M', time.localtime(row['mtime']))}",
            f"- {t('ex_from')}: `{row['path']}`", "", "---", ""]
    body = []
    for role, blks, ts in entries:
        stamp = ts[:19].replace("T", " ")
        body.append(f"## {t(ROLE_KEY.get(role, 'v_meta'))}" + (f"  <sub>{stamp}</sub>" if stamp else ""))
        body.append("")
        for kind, txt in blks:
            body.append(txt if kind == "text" else f"> {txt}")
            body.append("")
    return "\n".join(head + body)


# ───────────────────────── TUI ─────────────────────────
class UI:
    def __init__(self, stdscr):
        self.s = stdscr
        self.rows = load()
        self.orph = orphans()
        self.trash = scan_trash()
        self.reset_state()

    def reset_state(self):
        """把所有 UI 狀態設成初始值。與資料載入分開，測試才能餵假資料再叫這個——
        不然每加一個狀態欄位，那些手動組 UI 的檢查就會壞一次。"""
        self.mode = "sessions"          # sessions | orphans | trash
        self.sel = 0
        self.top = 0
        self.query = ""
        self.searching = False
        # 行內輸入只有一套：天數、新 session 的目錄、匯出路徑共用它。
        # 各寫一份的話 Esc／Ctrl+U／中日文輸入的行為遲早會不一致。
        self.inp = None                 # {"label","buf","cands","i","accept","digits"}
        self.view = None                # transcript 檢視器（None = 沒開）
        self.msg = ""
        self.pending_delete = None      # 需連按兩次 d
        self.pending_kill = None        # busy session 需連按兩次 K
        self.pending_rm = None          # 清除 job需連按兩次 R
        self.pending_restore = None     # 回收桶的還原／永久刪除需連按兩次
        self.detail = None
        self.picked = set()             # 已選取的 uuid
        self.grouped = True             # 依 project 分組（預設）
        self.collapsed = set()          # 收合中的 group（以 cwd 為鍵）
        # 游標落在第一條 session 而不是群組標題列上：分組模式一開就停在標題列的話，
        # 全工具最危險的 P（清整個 project）等於一啟動就對準了目標。
        self.sel = next((i for i, e in enumerate(self.display())
                         if e[0] != "header"), 0)

    # ---------- 資料 ----------
    def items(self):
        if self.mode == "trash":
            return self.trash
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
        if self.mode == "trash":
            return [("trash", b, None) for b in items]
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
            return obj if kind in ("session", "orphan", "trash") else None
        return None

    def current_entry(self):
        d = self.display()
        return d[self.sel] if 0 <= self.sel < len(d) else (None, None, None)

    def sel_key(self):
        """目前游標指著「誰」——用身分而非索引記住選取。

        清單是按 mtime 排序的，所以 `Enter` 接續一條 session 回來之後那條會跳到最前面，
        其餘全部往下移一格。只記索引的話，游標會停在原地、指到另一條 session——
        看起來像「工具自己亂跳」。
        """
        d = self.display()
        if not 0 <= self.sel < len(d):
            return None
        kind, obj, _ = d[self.sel]
        if kind == "header":
            return ("header", obj)
        if kind == "session":
            return ("session", obj["uuid"])
        if kind == "trash":
            return ("trash", obj["name"])
        return ("orphan", str(obj.get("job") or obj.get("pid") or obj.get("dir")))

    def restore_sel(self, key):
        """把游標放回同一個對象；對象不見了（例如剛被刪）就留在原位並夾回範圍內。"""
        d = self.display()
        if key:
            for i, (kind, obj, _) in enumerate(d):
                k = (("header", obj) if kind == "header" else
                     ("session", obj["uuid"]) if kind == "session" else
                     ("trash", obj["name"]) if kind == "trash" else
                     ("orphan", str(obj.get("job") or obj.get("pid") or obj.get("dir"))))
                if k == key:
                    self.sel = i
                    return
        self.sel = max(0, min(self.sel, len(d) - 1))

    def refresh_data(self):
        key = self.sel_key()
        self.rows, self.orph, self.trash = load(), orphans(), scan_trash()
        self.pending_delete = self.pending_kill = self.pending_rm = None
        self.pending_restore = None
        self.restore_sel(key)

    # ---------- 繪製 ----------
    def put(self, y, x, text, attr=0):
        h, w = self.s.getmaxyx()
        if 0 <= y < h and x < w:
            try:
                self.s.addstr(y, x, fit(text, w - x - 1), attr)
            except curses.error:
                pass

    def put_center(self, y, text, attr=0):
        """置中寫入一整列：用顯示寬度算左邊距，右側交給 put() 補滿，
        反白底色因此仍鋪滿整行（CJK 是雙寬，不能用 len()）。"""
        w = self.s.getmaxyx()[1]
        pad = max(0, (w - 1 - dwidth(text)) // 2)
        self.put(y, 0, " " * pad + text, attr)

    def draw(self):
        if self.view:
            self.s.erase()
            self.draw_view()
            if self.inp:
                h, _ = self.s.getmaxyx()
                head = self.inp["label"] + self.inp["buf"] + "▏"
                self.put(h - 2, 0, head, curses.A_BOLD)
                self.put(h - 2, dwidth(head),
                         t("nd_keys") if len(self.inp["cands"]) > 1 else t("in_keys"),
                         cp(P_DIM))
            self.s.refresh()
            return

        self.s.erase()
        h, w = self.s.getmaxyx()
        entries = self.display()
        # 群組標題列的數量欄靠右補到最寬的位數，KB 欄才會對齊——那一欄是拿來
        # 跨群組比大小的，參差會拖慢掃視。用實際位數而非固定寬度，才不會在
        # 某台機器的群組破千時安靜地又歪掉。
        nw = max((len(str(st["n"])) for k, _, st in entries if k == "header"), default=1)
        items = self.items()
        self.sel = max(0, min(self.sel, len(entries) - 1)) if entries else 0
        body = h - CHROME_ROWS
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
                     + t("t_sess", shown=len(items), total=len(self.rows), live=live)
                     + (t("t_pick", n=len(picked), kb=psize // 1024) if picked else "")
                     + t("t_ret", d=days, tag="" if explicit else t("t_def"))
                     + (t("t_soon", n=soon) if soon else "")
                     + (t("t_jobs", n=stale) if stale else "") + " ")
        elif self.mode == "trash":
            tot = sum(b["size"] for b in self.trash)
            title = (f" claude-sessions  ·  Claude Code {claude_version()}   "
                     + t("t_trash", n=len(self.trash), s=f"{tot // 1024} KB") + " ")
        else:
            nj = sum(1 for x in self.orph if x.get("type") == "job")
            np_ = len(self.orph) - nj
            title = (f" claude-sessions  ·  Claude Code {claude_version()}   "
                     + t("t_orph", n=len(self.orph), p=np_, j=nj) + " ")
        self.put_center(0, title.strip(), cp(P_BAR) | curses.A_BOLD
                        | (curses.A_REVERSE if not _COLOR_OK else 0))

        # 欄位標題
        if self.mode == "sessions":
            hdr = ("    " + fit(t("c_sess"), 10) + fit(t("c_name"), 32)
                   + ("" if self.grouped else " " + fit(t("c_proj"), 19))
                   + " " + fit(t("c_src"), 7) + " "
                   + rfit(t("c_size"), 8) + rfit(t("c_msgs"), 6) + rfit(t("c_last"), 10))
            if self.grouped:
                hdr = "  " + hdr
        elif self.mode == "trash":
            hdr = ("   " + fit(t("c_batch"), 18) + fit(t("c_when"), 20)
                   + rfit(t("c_cnt"), 10) + rfit(t("c_size"), 10) + "  " + fit(t("c_name"), 30))
        else:
            hdr = "   " + fit(t("c_kind"), 8) + " " + fit(t("c_id"), 12) + fit(t("c_why"), 46)
        # 表頭：用強調色 + 粗體 + 底線。先前是 dim 色再疊 A_DIM，暗上加暗導致難讀。
        self.put(1, 0, hdr, cp(P_HEAD) | curses.A_BOLD | curses.A_UNDERLINE
                 | (curses.A_DIM if not _COLOR_OK else 0))

        # 內容
        for i, ent in enumerate(entries[self.top:self.top + body]):
            y, idx = 2 + i, self.top + i
            # 不用 A_REVERSE：它會把整列填成色塊。游標改以粗體＋底線標示，
            # 主要內容區因此完全沒有底色。
            attr = ((cp(P_SEL) | curses.A_BOLD
                     | (curses.A_UNDERLINE if not _COLOR_OK else 0))
                    if idx == self.sel else cp(P_BASE))
            kind, it, stat = ent
            if kind == "header":
                arrow = "▸" if it in self.collapsed else "▾"
                # fit() 回滿 45 格後補一格空白：路徑填滿時才不會跟統計字串黏在一起
                line = (f" {arrow} {fit(it, 45)} " + t("grp", n=f"{stat['n']:>{nw}}")
                        + f"{stat['size']//1024:>8} KB"
                        + (t("grp_live", n=stat["live"]) if stat["live"] else ""))
                self.put(y, 0, line, attr | curses.A_BOLD)
                continue
            if kind == "session":
                indent = "  " if self.grouped else ""
                mark = ("●" if it["pid"] else " ") + ("▪" if it["kind"] == "bg" else " ") \
                       + ("⚙" if it.get("job") else " ")
                tick = "✓" if it["uuid"] in self.picked else " "
                # 尾巴那格空白併在 proj 裡：分組檢視沒有 project 欄，
                # 分開寫會在分組時多補一格、與表頭差一欄
                proj = "" if self.grouped else fit(
                    pathlib.Path(it["cwd"]).name if it["cwd"] else it["proj"].name, 19) + " "
                line = (f"{tick}{mark} {indent}{it['uuid'][:8]:<10}{fit(display_name(it), 31)} {proj}"
                        f"{fit(src_label(it), 7)} "
                        f"{rfit(str(it['size'] // 1024) + 'K', 8)}{rfit(it['msgs'] or '-', 6)}"
                        f"{rfit(ago(it['mtime']), 10)}")
            elif kind == "trash":
                first = it["sessions"][0]["name"] if it["sessions"] else ""
                line = (f"   {fit(it['name'], 18)}{fit(it['when'] or '-', 20)}"
                        + rfit(t("tr_sess", n=len(it["sessions"])) if it["manifest"]
                               else t("tr_files", n=it["files"]), 10)
                        + rfit(f"{it['size'] // 1024} KB", 10) + "  " + fit(first, 30))
            else:                                   # 殘留檢視
                if it.get("type") == "job":
                    line = f"   {fit(t('k_job'),8)} {it['job']:<12}{fit(it['why'], 46)}"
                else:
                    line = f"   {fit(t('k_proc'),8)} {it['pid']:<12}{fit('tty ' + (it['tty'] or '?'), 12)}{fit(it['why'], 40)}"
            self.put(y, 0, line, attr)
            if kind == "session" and _COLOR_OK and not attr:
                for off, ch, pid_ in ((1, mark[0], P_RUN), (2, mark[1], P_BGM), (3, mark[2], P_JOB)):
                    if ch.strip():
                        self.put(y, off, ch, cp(pid_) | curses.A_BOLD)

        if not entries:
            self.put(3, 3, t("tr_none") if self.mode == "trash" else t("empty"),
                     cp(P_DIM))

        # 底部
        if self.inp:
            head = self.inp["label"] + self.inp["buf"] + "▏"
            self.put(h - 3, 0, head, curses.A_BOLD)
            # 不疊 A_DIM：dim 色上再壓暗會讀不到，跟表頭當初踩的是同一個坑
            hint = t("nd_keys") if len(self.inp["cands"]) > 1 else t("in_keys")
            self.put(h - 3, dwidth(head), hint, cp(P_DIM))
        elif self.searching:
            self.put(h - 3, 0, t("search") + self.query + "▏", curses.A_BOLD)
        elif self.msg:
            self.put(h - 3, 0, self.msg, curses.A_BOLD)
        k1, k2 = ((t("menu1"), t("menu2")) if self.mode == "sessions" else
                  (t("menu1t"), t("menu2t")) if self.mode == "trash" else
                  (t("menu1o"), t("menu2o")))
        # 兩列選單以「整塊」置中：共用同一個左緣（取較寬那列計算），
        # 各自置中會讓兩列左緣參差不齊。
        pad = " " * max(0, (w - 1 - max(dwidth(k1), dwidth(k2))) // 2)
        bar = cp(P_BAR) | (curses.A_REVERSE if not _COLOR_OK else 0)
        self.put(h - 2, 0, pad + k1, bar)
        self.put(h - 1, 0, pad + k2, bar)

        if self.detail:
            self.draw_overlay(self.detail)
        self.s.refresh()

    def show_detail(self, rows):
        """開資訊面板。`rows` 是 [(文字, 可開啟的路徑或 None)]。

        帶路徑的列可以用 Enter 打開來看——面板列出的路徑裡，transcript 與 plan
        本來就是可讀的文字，只給路徑卻不能開，等於逼人離開工具再 cat 一次。
        """
        rows = [(x, None) if isinstance(x, str) else x for x in rows]
        self.detail = {"rows": rows, "top": 0,
                       "sel": next((i for i, (_, pa) in enumerate(rows) if pa), -1)}

    def detail_picks(self):
        """面板裡「可以拿來做事」的列＝帶路徑的那些。其餘只是資訊，停上去沒有意義。"""
        return [i for i, (_, pa) in enumerate(self.detail["rows"]) if pa]

    def detail_move(self, delta):
        """游標只在可開啟的路徑之間跳；沒有任何路徑時（殘留／回收桶面板）改成捲動。"""
        d, picks = self.detail, self.detail_picks()
        if not picks:
            self.detail_scroll(1 if delta > 0 else -1)
            return
        step = 1 if delta > 0 else -1
        k = picks.index(d["sel"]) if d["sel"] in picks else (0 if step > 0 else len(picks) - 1)
        if d["sel"] in picks:
            k = max(0, min(k + step, len(picks) - 1))
        d["sel"] = picks[k]
        self.detail_reveal()

    def detail_reveal(self):
        """把游標捲進可視範圍。"""
        d, body = self.detail, self.detail_body()
        if d["sel"] < d["top"]:
            d["top"] = d["sel"]
        elif d["sel"] >= d["top"] + body:
            d["top"] = d["sel"] - body + 1

    def detail_scroll(self, delta):
        """捲動畫面，游標不動——面板上半部是純資訊，要讀就得能捲過去。"""
        d, body = self.detail, self.detail_body()
        d["top"] = max(0, min(d["top"] + delta, max(0, len(d["rows"]) - body)))

    def detail_body(self):
        """面板內可視的列數。與 draw_overlay 用同一個算法，不各寫一次。"""
        h, _ = self.s.getmaxyx()
        d = self.detail
        return max(1, min(h - 4, len(d["rows"]) + 2) - 2) if d else 1

    def draw_overlay(self, d):
        h, w = self.s.getmaxyx()
        rows = d["rows"]
        bw = min(w - 4, max((dwidth(x) for x, _ in rows), default=20) + 6)
        bh = min(h - 4, len(rows) + 2)
        body = max(1, bh - 2)
        d["top"] = max(0, min(d["top"], max(0, len(rows) - body)))
        y0, x0 = (h - bh) // 2, (w - bw) // 2
        for y in range(bh):                       # 先清出區域（無底色）
            self.put(y0 + y, x0, " " * bw)
        self.put(y0, x0, "─" * bw, cp(P_DIM))
        self.put(y0 + bh - 1, x0, "─" * bw, cp(P_DIM))
        # 提示畫在下框上，不放進內容列——內容會捲，提示不能跟著捲走。
        hint = t("d_keys") if self.detail_picks() else t("d_keys2")
        if len(rows) > body:
            hint = f"{d['top'] + body}/{len(rows)}   " + hint
        self.put(y0 + bh - 1, x0 + 2, f" {fit(hint, max(4, bw - 6))} ", cp(P_DIM))
        for i, (txt, pa) in enumerate(rows[d["top"]:d["top"] + body]):
            # 游標所在列一律反白，**不管那列有沒有路徑**。原本只在帶路徑的列畫，
            # 於是游標走到資訊列時就「消失」——看起來像卡住，其實只是看不見，
            # 按幾下上就得按幾下下才回得來。
            attr = cp(P_SEL) | curses.A_BOLD if d["top"] + i == d["sel"] else cp(P_BASE)
            self.put(y0 + 1 + i, x0 + 2, fit(txt, bw - 4), attr)


    # ---------- 動作 ----------
    def act_detail_project(self, cwd, stat):
        """分組檢視中對群組標題列按 `i`：整個 project 的概況。

        單看一條 session 看不出「這個 project 佔了多少、還有沒有人在跑、
        清掉會連什麼一起走」——那些是 project 層的問題，答案在這裡。
        """
        rows = [r for r in self.items()
                if (r["cwd"] or f"({r['proj'].name})") == cwd]
        if not rows:
            return
        proj = rows[0]["proj"]
        mem = proj / "memory"
        memsz = sum(f.stat().st_size for f in mem.rglob("*") if f.is_file()) if mem.is_dir() else 0
        days, _ = read_cleanup_days()
        soon = [r for r in rows if days_left(r["mtime"], days) <= 7]
        lo, hi = min(r["mtime"] for r in rows), max(r["mtime"] for r in rows)
        fmt = "%Y-%m-%d %H:%M"
        lines = [t("d_p_title"), "",
                 f"{fit(t('d_cwd'), LABEL_W)} {cwd}",
                 f"{fit(t('d_dir'), LABEL_W)} {proj}",
                 f"{fit(t('d_nsess'), LABEL_W)} {stat['n']}"
                 + (f"　·　{t('d_running')} {stat['live']}" if stat["live"] else ""),
                 f"{fit(t('d_size'), LABEL_W)} {stat['size'] // 1024} KB",
                 f"{fit(t('d_mem'), LABEL_W)} " + (f"{memsz // 1024} KB" if memsz else t("d_none")),
                 f"{fit(t('d_conf'), LABEL_W)} "
                 + (t("d_conf_y") if cwd in project_cwds().values() else t("d_none")),
                 f"{fit(t('d_span'), LABEL_W)} {time.strftime(fmt, time.localtime(lo))}"
                 f"  →  {time.strftime(fmt, time.localtime(hi))}",
                 f"{fit(t('d_autodel'), LABEL_W)}{t('t_ret', d=days, tag='').strip()}"
                 + (t("sep") + t("d_soon_n", n=len(soon)) if soon else ""),
                 "", t("d_slist")]
        for r in sorted(rows, key=lambda x: x["mtime"], reverse=True)[:10]:
            lines.append(f"  {'●' if r['pid'] else ' '} {r['uuid'][:8]}  "
                         f"{fit(display_name(r), 34)} {rfit(str(r['size'] // 1024) + 'K', 8)}"
                         f"{rfit(ago(r['mtime']), 10)}")
        if len(rows) > 10:
            lines.append(t("d_more", n=len(rows) - 10))
        self.show_detail(lines)

    def act_detail_trash(self):
        """回收桶批次的內容：manifest 有什麼就顯示什麼，沒有也照樣能看檔案數。"""
        b = self.current()
        if not b:
            return
        lines = [t("c_batch") + "  " + b["name"], "",
                 f"{fit(t('d_t_when'), LABEL_W)} {b['when'] or '-'}",
                 f"{fit(t('d_t_dir'), LABEL_W)} {b['path']}",
                 f"{fit(t('d_t_files'), LABEL_W)} {b['files']}　·　{b['size'] // 1024} KB",
                 f"{fit(t('d_t_hist'), LABEL_W)} {b['history']}"]
        if b["manifest"]:
            lines += ["", t("d_t_sess")]
            for x in b["sessions"][:12]:
                lines.append(f"  {x['uuid'][:8]}  {fit(x.get('name') or '-', 34)} {x.get('cwd', '')}")
            if len(b["sessions"]) > 12:
                lines.append(t("d_more", n=len(b["sessions"]) - 12))
        else:
            lines += [""] + dwrap(t("d_t_nomani"), 76)
        self.show_detail(lines)

    def act_detail_orphan(self):
        """殘留檢視的 `i`。三種列各有各的欄位，共用同一個覆蓋層。"""
        it = self.current()
        if not it:
            return
        kind = it.get("type")
        if kind == "job":
            lines = [t("d_o_job"), "",
                     f"{fit(t('d_jobid'), LABEL_W)} {it['job']}",
                     f"{fit(t('d_state'), LABEL_W)} {it['state']}"
                     + (f"  ·  {it['detail']}" if it.get("detail") else ""),
                     f"{fit(t('d_sid'), LABEL_W)} {it.get('sessionId') or t('d_none')}",
                     f"{fit(t('d_created'), LABEL_W)} {(it.get('createdAt') or '')[:19].replace('T', ' ') or '-'}",
                     f"{fit(t('d_size'), LABEL_W)} {it['size']} bytes",
                     f"{fit(t('d_wt'), LABEL_W)} {it.get('worktree') or t('d_none')}",
                     f"{fit(t('d_intent'), LABEL_W)} {(it.get('intent') or '-')[:56]}",
                     f"{fit(t('d_dir'), LABEL_W)} {it.get('path') or '-'}",
                     "", f"{fit(t('d_why'), LABEL_W)} {it['why']}",
                     "", t("d_pressr")]
        else:
            lines = [t("d_o_proc"), "",
                     f"{fit(t('d_pid'), LABEL_W)} {it['pid']}",
                     f"{fit(t('d_ppid'), LABEL_W)} {it['ppid']}",
                     f"{fit(t('d_tty'), LABEL_W)} {it['tty'] or '-'}",
                     "", f"{fit(t('d_why'), LABEL_W)} {it['why']}",
                     "", t("d_cmd")] + ["  " + l for l in dwrap(it["cmd"], 76)]
            lines += ["", t("d_pressk")]
        self.show_detail(lines)

    def act_detail(self):
        if self.mode == "trash":
            self.act_detail_trash()
            return
        if self.mode == "orphans":
            self.act_detail_orphan()
            return
        d = self.display()
        if self.grouped and 0 <= self.sel < len(d) and d[self.sel][0] == "header":
            self.act_detail_project(d[self.sel][1], d[self.sel][2])
            return
        r = self.current()
        if not r:
            return
        tgt = delete_targets(r, self.rows)
        hh = history_hits(r["uuid"])
        lines = [
            f"{fit(t('d_uuid'), LABEL_W)} {r['uuid']}",
            f"{fit(t('d_name'), LABEL_W)} {display_name(r)}" + (t("d_byuser") if r["custom"] else t("d_byai")),
            f"{fit(t('d_cwd'), LABEL_W)} {r['cwd'] or '-'}",
            f"{fit(t('d_proj'), LABEL_W)} {r['proj'].name}",
            f"{fit(t('d_branch'), LABEL_W)} {r['branch'] or '-'} / {r['ver'] or '-'}",
            f"{fit(t('d_entry'), LABEL_W)} {r['entry'] or '-'}" + (t("d_bg") if r["kind"] == "bg" else ""),
            f"{fit(t('d_sizemsg'), LABEL_W)} {r['size']//1024} KB / {r['msgs'] or '-'} {t('d_msgs_u')}",
            f"{fit(t('d_last'), LABEL_W)} {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['mtime']))}",
            f"{fit(t('d_autodel'), LABEL_W)} {_retention_line(r)}",
            (f"{fit(t('d_running'), LABEL_W)} pid {r['pid']} ({r['status']}) {r['runname']}"
             if r["pid"] else f"{fit(t('d_running'), LABEL_W)} {t('d_no')}"),
            "",
            f"{fit(t('d_first'), LABEL_W)} {r['first'][:60] or '-'}",
            f"{fit(t('d_lastp'), LABEL_W)} {(r['last'] or '')[:60] or '-'}",
            "",
            t("d_willdel", n=len(tgt)) + (t("d_hist", n=hh) if hh else ""),
        ]
        lines += [(f"   {x}", x) for x in tgt]    # 面板可捲動，所以不再截斷
        j = r.get("job")
        if j:
            lines += ["", t("d_jobsec"),
                      f"{fit(t('d_jobid'), LABEL_W)} {j['job']}",
                      f"{fit(t('d_state'), LABEL_W)} {j['state']}" + (f"  ·  {j['detail']}" if j["detail"] else ""),
                      f"{fit(t('d_created'), LABEL_W)} {j['createdAt'][:19].replace('T', ' ')}",
                      f"{fit(t('d_size'), LABEL_W)} {j['size']} bytes",
                      f"{fit(t('d_wt'), LABEL_W)} {j['worktree'] or t('d_none')}"
                      + (t("d_wtwarn") if j["worktree"] else ""),
                      f"{fit(t('d_intent'), LABEL_W)} {(j['intent'] or '-')[:56]}",
                      t("d_pressr")]
        else:
            lines += ["", f"{fit(t('d_jobid'), LABEL_W)} {t('d_none')}"]
        self.show_detail(lines)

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
            self.msg = t("d_allrun")
            return

        if self.pending_delete != key:
            self.pending_delete = key
            # 預覽的路徑數也要用同一套「排除本批」的算法，不然數字會少報
            gone = {r["uuid"] for r in dead}
            rest = [o for o in self.rows if o["uuid"] not in gone]
            paths = sum(len(delete_targets(r, rest)) for r in dead)
            hh = history_filter_count([r["uuid"] for r in dead])
            names = t("sep").join(f"{r['uuid'][:8]} {display_name(r)}" for r in dead[:4])
            if len(dead) > 4:
                names += t("d_more", n=len(dead))
            self.msg = t("d_confirm", names=names, p=paths,
                         h=t("d_hist", n=hh) if hh else "",
                         a=t("d_alive", n=len(alive)) if alive else "")
            return

        ok, removed, hh, skipped, errors = delete_many(batch, self.rows)
        self.pending_delete = None
        self.picked -= {r["uuid"] for r in batch}
        parts = [t("d_done", n=ok, p=removed)]
        if hh: parts.append(t("d_hdone", n=hh))
        if skipped: parts.append(t("d_skip", n=len(skipped)))
        if errors: parts.append(t("d_fail", n=len(errors), e=errors[0][1]))
        self.msg = t("sep").join(parts)
        self.refresh_data()

    def act_kill(self):
        it = self.current()
        if not it:
            return
        if self.mode == "orphans" and it.get("type") == "job":
            self.msg = t("k_isjob")
            return
        pid = it.get("pid") if self.mode == "sessions" else it["pid"]
        if not pid:
            self.msg = t("k_none")
            return

        # 防護 1：不能殺掉自己所在的 session（或本程序的祖先）
        if (self.mode == "sessions" and SELF_SESSION and it["uuid"] == SELF_SESSION) or pid in ancestors():
            self.msg = t("k_self")
            return

        # 防護 2：busy 的 session 會中斷當前回合，比照 d 要求連按兩次
        if self.mode == "sessions" and it.get("status") == "busy" and self.pending_kill != pid:
            self.pending_kill = pid
            self.msg = t("k_busy", p=pid)
            return

        try:
            if self.mode == "sessions":
                _, self.msg = stop_session(it)
            else:                                  # 殘留程序沒有 job，只能送訊號
                os.kill(pid, 15)
                self.msg = t("k_kill", p=pid)
            self.pending_kill = None
            time.sleep(0.5)
            self.refresh_data()
        except Exception as e:
            self.msg = t("kill_fail", e=e)

    def act_rm(self):
        """清除 job（`claude rm <job-id>`）。對話完全不受影響。"""
        if self.mode == "orphans":
            it = self.current()
            if not it or it.get("type") != "job":
                self.msg = t("k_isjob")
                return
            jobs = [it]
        else:
            picked = [r for r in self.rows if r["uuid"] in self.picked and r.get("job")]
            if not picked:
                r = self.current()
                if not r:
                    return
                if not r.get("job"):
                    self.msg = t("r_nojob")
                    return
                if r["pid"]:
                    self.msg = t("r_running")
                    return
                picked = [r]
            else:
                alive = [r for r in picked if r["pid"]]
                if alive:
                    self.msg = t("r_running")
                    return
            jobs = [r["job"] for r in picked]

        key = ",".join(sorted(j["job"] for j in jobs))
        wt = [j for j in jobs if j["worktree"]]
        if self.pending_rm != key:
            self.pending_rm = key
            self.msg = t("r_confirm", n=len(jobs),
                         w=t("r_wt", n=len(wt), p=wt[0]["worktree"]) if wt else "")
            return

        ok, fail = 0, []
        for j in jobs:
            good, msg = remove_job(j["job"])
            ok += 1 if good else 0
            if not good:
                fail.append(msg)
        self.pending_rm = None
        self.msg = t("r_done", n=ok) + (t("r_fail", n=len(fail), e=fail[0]) if fail else "")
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
            self.msg = t("o_busy", p=r["pid"])
            return
        if r["pid"] and job.get("job"):
            cmd, cwd, what = ["claude", "attach", job["job"]], r["cwd"] or None, f"attach {job['job']}"
        elif r["pid"]:
            self.msg = t("o_nojob", p=r["pid"])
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
            print(t("o_fail", e=e), flush=True)
            time.sleep(2)
        finally:
            curses.flushinp()
            self.s.clear()
            self.s.refresh()
        self.msg = t("o_back", w=what)
        self.refresh_data()

    def open_input(self, label, buf, accept, cands=None, digits=False):
        """開一列行內輸入。`accept(buf)` 回 True 表示收工關閉，False 表示留著讓人改。"""
        cands = [c for c in (cands or []) if c]
        self.inp = {"label": label, "buf": buf, "cands": cands or [buf],
                    "i": 0, "accept": accept, "digits": digits}
        self.msg = ""

    def default_dir(self):
        """新 session 的預設目錄 = 游標指著的那個 project。

        分組檢視裡把游標移到群組標題列就等於選那個 project，
        所以「選目錄」多數時候不必打字，移游標就好。
        """
        if self.mode == "sessions":
            d = self.display()
            if 0 <= self.sel < len(d):
                kind, obj, _ = d[self.sel]
                cwd = obj if kind == "header" else (obj.get("cwd") or "")
                if cwd and pathlib.Path(cwd).is_dir():
                    return cwd
        return os.getcwd()

    def dir_candidates(self, first):
        """Tab 循環的候選：預設值 → 已知 project（近期優先）→ 工具自己的 cwd → 家目錄。"""
        out = [first]
        for r in self.rows:                      # rows 已按 mtime 由新到舊
            c = r.get("cwd")
            if c and c not in out and pathlib.Path(c).is_dir():
                out.append(c)
        for c in (os.getcwd(), str(pathlib.Path.home())):
            if c not in out:
                out.append(c)
        return out

    def act_new(self, persist=True):
        """問要在哪個目錄開新 session；預設值是游標指著的那個 project。

        直接 Enter 就是舊行為（在選中那條的 cwd 開），所以常用情境只多一個 Enter。
        """
        d = self.default_dir()
        self.open_input(t("nd_in"), d,
                        lambda buf: self.start_new(buf, persist),
                        cands=self.dir_candidates(d))

    def start_new(self, raw, persist):
        """把輸入列的目錄開成 session。

        persist=False 時設 CLAUDE_CODE_SKIP_PROMPT_HISTORY=1 —— 對話照跑但完全不落地。
        （`--no-session-persistence` 只能配 `--print`，互動模式必須走環境變數。）
        """
        raw = (raw or "").strip()
        if not raw:
            self.msg = t("nd_empty"); return False
        cwd = pathlib.Path(raw).expanduser()
        if not cwd.is_dir():
            self.msg = t("nd_bad", p=raw); return False   # 留在輸入列，讓人改
        extra = None if persist else {"CLAUDE_CODE_SKIP_PROMPT_HISTORY": "1"}
        self.spawn(["claude"], str(cwd), t("o_new") + ("" if persist else t("o_nosave")), extra)
        return True

    def accept_days(self, buf):
        try:
            write_cleanup_days(int(buf))
            self.msg = t("set_ok", n=int(buf))
            return True
        except Exception as e:
            self.msg = t("set_fail", e=e)
            return False

    def act_restore(self):
        """還原游標所在的回收桶批次。連按兩次 Enter 確認——它會寫回 ~/.claude。"""
        b = self.current()
        if self.mode != "trash" or not b:
            return
        if not trash_name_ok(b["name"]):          # 目錄名怪就不動手，理由見 trash_name_ok
            self.msg = t("tr_bad", p=b["name"]); return
        if self.pending_restore != ("r", b["name"]):
            self.pending_restore = ("r", b["name"])
            self.msg = t("tr_ask", p=b["name"], n=len(b["sessions"]))
            return
        self.pending_restore = None
        try:
            back, skip, hb = restore_batch(b["name"])
        except Exception as e:
            self.msg = t("tr_fail", e=e); return
        self.msg = t("tr_ok", n=back, h=hb, s=skip)
        self.refresh_data()

    def act_trash_rm(self):
        """永久刪掉一批回收桶內容。這個**沒有**後悔藥，所以訊息裡明講。"""
        b = self.current()
        if self.mode != "trash" or not b:
            return
        if not trash_name_ok(b["name"]):
            self.msg = t("tr_bad", p=b["name"]); return
        if self.pending_restore != ("d", b["name"]):
            self.pending_restore = ("d", b["name"])
            self.msg = t("tr_rmask", p=b["name"], n=b["files"])
            return
        self.pending_restore = None
        try:
            shutil.rmtree(b["path"])
        except Exception as e:
            self.msg = t("tr_fail", e=e); return
        self.msg = t("tr_rmok", p=b["name"])
        self.refresh_data()

    def open_path(self, path):
        """把一個路徑攤成可捲動的檢視。三種形狀分別處理，讀不動就照實說。"""
        pa = pathlib.Path(path)
        try:
            if pa.is_dir():
                items = sorted(pa.iterdir())
                lines = [("head", str(pa))] + [
                    ("text", f"  {x.name}" + ("/" if x.is_dir() else
                             f"   {x.stat().st_size} bytes")) for x in items[:2000]]
                if not items:
                    lines.append(("fold", t("op_emptydir")))
                self.view = {"lines": lines, "top": 0, "row": None, "n": len(items),
                             "title": pa.name}
                return
            if not pa.exists():
                self.msg = t("op_gone", p=pa); return
            size = pa.stat().st_size
            if pa.suffix == ".jsonl" and pa.parent.parent.name == "projects":
                row = next((r for r in self.rows if r["path"] == pa), None)
                if row:
                    self.act_view(row); return    # 是 transcript → 直接用對話檢視
            pass
            if size > 4_000_000:                  # 別把幾十 MB 讀進記憶體
                self.msg = t("op_toobig", n=size // 1024 // 1024); return
            _, w = self.s.getmaxyx()
            raw = pa.read_text(encoding="utf-8", errors="replace")
            lines = [("head", str(pa))]
            for ln in raw.splitlines() or [""]:
                lines += [("text", "  " + x) for x in (dwrap(ln, max(20, w - 4))
                                                       if ln.strip() else [""])]
            self.view = {"lines": lines, "top": 0, "row": None,
                         "n": len(raw.splitlines()), "title": pa.name}
        except Exception as e:
            self.msg = t("op_fail", e=e)

    def act_view(self, row=None):
        """開 transcript 檢視器。純唯讀，不動任何檔案、不接續對話、不算額度。"""
        r = row or (self.current() if self.mode == "sessions" else None)
        if not r:
            self.msg = t("v_nosess"); return
        h, w = self.s.getmaxyx()
        entries = transcript_entries(r["path"])
        lines = []
        for role, blks, ts in entries:
            lines.append(("head", f"{t(ROLE_KEY.get(role, 'v_meta'))}  {ts[:19].replace('T', ' ')}"))
            for kind, txt in blks:
                for raw in (txt or "").splitlines() or [""]:
                    for piece in (dwrap(raw, max(20, w - 4)) if raw.strip() else [""]):
                        lines.append((kind, "  " + piece))
            lines.append(("blank", ""))
        if not lines:
            self.msg = t("v_empty"); return
        self.view = {"lines": lines, "top": 0, "row": r, "n": len(entries),
                     "title": display_name(r)}

    def draw_view(self):
        h, w = self.s.getmaxyx()
        v = self.view
        self.put_center(0, t("v_title", n=v.get("title") or "-", c=v["n"]),
                        cp(P_BAR) | curses.A_BOLD
                        | (curses.A_REVERSE if not _COLOR_OK else 0))
        body = h - 2
        for i, (kind, txt) in enumerate(v["lines"][v["top"]:v["top"] + body]):
            attr = (cp(P_HEAD) | curses.A_BOLD if kind == "head" else
                    cp(P_DIM) if kind == "fold" else cp(P_BASE))
            self.put(1 + i, 0, txt, attr)
        pos = f"{min(v['top'] + body, len(v['lines']))}/{len(v['lines'])}"
        self.put(h - 1, 0, pos, cp(P_DIM))

    def act_export(self):
        """把選中的 session 匯出成 markdown。路徑走同一套行內輸入。"""
        r = (self.view or {}).get("row") or (self.current() if self.mode == "sessions" else None)
        if not r:
            self.msg = t("v_nosess"); return
        slug = re.sub(r"[^\w.-]+", "-", display_name(r))[:40].strip("-") or "session"
        name = f"{r['uuid'][:8]}-{slug}.md"
        self.open_input(t("ex_in"), str(pathlib.Path.cwd() / name),
                        lambda buf: self.do_export(r, buf),
                        cands=[str(pathlib.Path.cwd() / name),
                               str(pathlib.Path.home() / name),
                               str(pathlib.Path(r["cwd"]) / name) if r["cwd"] else ""])

    def do_export(self, row, raw):
        raw = (raw or "").strip()
        if not raw:
            self.msg = t("nd_empty"); return False
        out = pathlib.Path(raw).expanduser()
        if out.exists():                          # 不覆蓋，換個名字就好
            self.msg = t("ex_exists", p=out); return False
        try:
            entries = transcript_entries(row["path"])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(export_markdown(row, entries), encoding="utf-8")
        except Exception as e:
            self.msg = t("ex_fail", e=e); return False
        self.msg = t("ex_ok", n=len(entries), p=out)
        return True

    def act_copy(self):
        r = self.current()
        if r and self.mode == "sessions":
            osc52(r["uuid"])
            self.msg = t("copied", u=r["uuid"])

    # ---------- 主迴圈 ----------
    def run(self):
        curses.curs_set(0)
        self.s.keypad(True)
        # 讓終端機自己的背景透出來。不呼叫這兩行的話，ncurses 會用它內建的
        # 預設色對填滿整個畫面——看起來就是「明明沒設底色卻有底色」，
        # 而且不是終端機主題的顏色。use_default_colors() 讓 -1 代表「終端機預設」。
        init_theme()
        try:
            self.s.bkgd(" ", cp(P_BASE))          # 底色交給主題；default 主題＝終端機自己的
        except curses.error:
            pass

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
                d = self.detail
                body = self.detail_body()
                if c in (ord("q"), 27):
                    self.detail = None
                elif c in (ord("j"), curses.KEY_DOWN):
                    self.detail_move(1)
                elif c in (ord("k"), curses.KEY_UP):
                    self.detail_move(-1)
                elif c == curses.KEY_NPAGE:
                    self.detail_scroll(body)
                elif c == curses.KEY_PPAGE:
                    self.detail_scroll(-body)
                elif c == ord("g"):
                    d["top"] = 0
                elif c == ord("G"):
                    self.detail_scroll(len(d["rows"]))
                elif c in (10, 13, curses.KEY_ENTER):
                    pa = d["rows"][d["sel"]][1] if 0 <= d["sel"] < len(d["rows"]) else None
                    if pa:
                        # 記住從哪裡來：看完檔案 q 回來，應該回到這個面板而不是清單。
                        # 開不起來（太大、路徑沒了）就原地留著，讓人換一個選。
                        self.detail = None
                        self.open_path(pa)
                        if self.view:
                            self.view["back"] = d
                        else:
                            self.detail = d
                else:
                    self.detail = None            # 其他鍵仍然關掉，維持舊習慣
                d and d.__setitem__("sel", max(0, min(d["sel"], len(d["rows"]) - 1)))
                continue

            if self.view and not self.inp:
                v, hh = self.view, self.s.getmaxyx()[0] - 2
                if c in (ord("q"), 27):
                    self.detail = v.get("back")   # 從 i 面板進來的就回面板
                    self.view = None
                elif c in (ord("j"), curses.KEY_DOWN):
                    v["top"] += 1
                elif c in (ord("k"), curses.KEY_UP):
                    v["top"] -= 1
                elif c == curses.KEY_NPAGE or c == 6:
                    v["top"] += hh
                elif c == curses.KEY_PPAGE or c == 2:
                    v["top"] -= hh
                elif c == ord("g"):
                    v["top"] = 0
                elif c == ord("G"):
                    v["top"] = len(v["lines"]) - hh
                elif c == ord("e"):
                    self.act_export()
                v["top"] = max(0, min(v["top"], max(0, len(v["lines"]) - hh)))
                continue

            if self.inp:
                inp = self.inp
                if c in (10, 13, curses.KEY_ENTER):
                    if inp["accept"](inp["buf"]):
                        self.inp = None            # accept 回 False 就留著讓人改
                elif c == 27:
                    self.inp = None
                elif c == 9 and len(inp["cands"]) > 1:   # Tab：循環候選，整條換掉
                    inp["i"] = (inp["i"] + 1) % len(inp["cands"])
                    inp["buf"] = inp["cands"][inp["i"]]
                elif c == 21:                      # Ctrl+U：清空
                    inp["buf"] = ""
                elif c in (curses.KEY_BACKSPACE, 127, 8):
                    inp["buf"] = inp["buf"][:-1]
                elif ch and ch.isprintable() and (not inp["digits"] or ch.isdigit()):
                    inp["buf"] += ch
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
            if c not in (ord("d"), 10, 13, curses.KEY_ENTER):
                self.pending_restore = None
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
                    self.msg = t("cleared")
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
                self.msg = t("grouped") if self.grouped else t("flat")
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
            elif c == ord("T"):
                global THEME
                THEME = THEME_NAMES[(THEME_NAMES.index(THEME) + 1) % len(THEME_NAMES)]
                save_theme(THEME)
                init_theme()
                try:
                    self.s.bkgd(" ", cp(P_BASE))
                except curses.error:
                    pass
                self.msg = t("themeset", v=THEME)
            elif c == ord("L"):
                global LANG
                LANG = LANGS[(LANGS.index(LANG) + 1) % len(LANGS)]
                save_lang(LANG)
                self.msg = t("langset", v=LANG_LABEL[LANG])
            elif c == ord("c"):
                days, _ = read_cleanup_days()
                self.open_input(t("days_in"), str(days), self.accept_days, digits=True)
            elif c == ord("/") and self.mode == "sessions":
                self.searching, self.query = True, ""
            elif c in (10, 13, curses.KEY_ENTER):
                self.act_restore() if self.mode == "trash" else self.act_open()
            elif c == ord("i"):
                self.act_detail()
            elif c == ord("v"):
                self.act_view()
            elif c == ord("E"):
                self.act_export()
            elif c == ord("n"):
                self.act_new(persist=True)
            elif c == ord("N"):
                self.act_new(persist=False)
            elif c == ord("d"):
                self.act_trash_rm() if self.mode == "trash" else self.act_delete()
            elif c == ord("K"):
                self.act_kill()
            elif c == ord("R"):
                self.act_rm()
            elif c == ord("y"):
                self.act_copy()
            elif c == ord("o"):
                self.mode = "orphans" if self.mode != "orphans" else "sessions"
                self.sel = self.top = 0
            elif c == ord("t"):
                self.mode = "trash" if self.mode != "trash" else "sessions"
                self.sel = self.top = 0
            elif c == ord("r"):
                self.refresh_data()
                self.msg = t("rescan")


def main():
    global VERBOSE, LANG
    LANG = load_lang()                      # 先定語言，--help 才會跟著翻譯
    for i, v in enumerate(sys.argv):        # --lang 必須在建 parser 前生效
        if v == "--lang" and i + 1 < len(sys.argv) and sys.argv[i + 1] in LANGS:
            LANG = sys.argv[i + 1]
        elif v.startswith("--lang=") and v.split("=", 1)[1] in LANGS:
            LANG = v.split("=", 1)[1]
    if "--lang" in sys.argv or any(v.startswith("--lang=") for v in sys.argv):
        pass                                # 值已在上面套用；auto 於解析後處理
    ap = argparse.ArgumentParser(description=t("h_desc"))
    ap.add_argument("--list", action="store_true", help=t("h_list"))
    ap.add_argument("--orphans", action="store_true", help=t("h_orph"))
    ap.add_argument("--json", action="store_true", help=t("h_json"))
    ap.add_argument("--cwd", metavar=t("h_kw"), help=t("h_cwd"))
    ap.add_argument("--entry", metavar=t("h_src"), help=t("h_entry"))
    ap.add_argument("--lang", choices=LANGS + ("auto",), help=t("h_lang"))
    ap.add_argument("--theme", metavar="NAME", help=t("h_theme"))
    ap.add_argument("--trash", action="store_true", help=t("h_trash"))
    ap.add_argument("--restore", metavar=t("h_dir"), help=t("h_rest"))
    ap.add_argument("--cleanup-days", type=int, metavar="N",
                    help=t("h_days"))
    a = ap.parse_args()

    if a.lang == "auto":                    # 清除已存偏好，回到自動偵測
        try:
            CONFIG.unlink()
        except OSError:
            pass
        LANG = detect_lang()
        print(t("lang_auto", v=LANG_LABEL[LANG]))
    elif a.lang:
        LANG = a.lang                       # 只影響本次執行，不寫入設定

    global THEME
    THEME = load_theme()
    if a.theme == "list":
        print(t("themes") + ", ".join(THEME_NAMES)); return
    if a.theme:
        if a.theme not in THEMES:
            sys.exit(t("themes") + ", ".join(THEME_NAMES))
        THEME = a.theme                     # 只影響本次執行

    if a.trash:
        cli_trash(); return
    if a.restore:
        cli_restore(a.restore); return

    if a.cleanup_days is not None:
        try:
            write_cleanup_days(a.cleanup_days)
            print(t("days_ok", n=a.cleanup_days, y=f"{a.cleanup_days/365:.1f}"))
        except Exception as e:
            sys.exit(t("set_fail", e=e))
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
