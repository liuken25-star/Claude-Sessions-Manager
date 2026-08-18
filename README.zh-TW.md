# Claude Sessions Manager

**繁體中文** · [English](README.md)

跨 project 管理 [Claude Code](https://code.claude.com) 的 session：列出、開啟、停止、清理、刪除。
純 Python 標準函式庫（`curses`），**無外部相依**。

```
 claude-sessions  ·  Claude Code 2.1.234   3/3 sessions   執行中 1   保留 3650 天   ⚙ 1 個 job 可清理
      session   名稱                             來源        大小  訊息  最後活動
 ▾ /home/liuken/work/my-app                      2 個 session    5270 KB   執行中 1
 ●     78bd1ada  重構 auth 模組                  cli        5254K  1685     5秒前
  ▪⚙   3cb79623  跑測試套件                      sdk          16K     7     1時前
 ▾ /home/liuken/work/infra                       1 個 session     117 KB
       452b14ce  排查 CI 失敗                    vscode      117K    55     3時前

 Enter 開啟   n 新開   N 新開(不留)   i 詳情   Space 選取   a 全選   P 清 project
 Tab 分組    / 搜尋   d 刪除     K 停止   R 清 job   o 殘留   L 語言   T 主題   q 離開
```

## 它補的是什麼

Claude Code 官方工具有幾個缺口：

| 想做的事 | 官方 | 本工具 |
|---|---|---|
| 跨 project 列出所有 session | 只有 TUI（`/resume` picker 按 `Ctrl+A`） | ✅ 也有非互動模式，可腳本化 |
| 刪除**單一** session | ❌ 無指令（只有 project 粒度的 `claude project purge`） | ✅ 含完整 on-disk 足跡 |
| 找出 SSH 斷線殘留的程序 | ❌ | ✅ |
| 清掉已完成但沒清的 job | 只能逐一 `claude rm <id>` | ✅ 可批次 |
| 看 `claude -p` 產生的 session | ❌ 對 picker 隱形 | ✅ `--entry sdk-cli` |

## 安裝

```bash
git clone https://github.com/liuken25-star/Claude-Sessions-Manager.git
cd Claude-Sessions-Manager
./claude-sessions.py
```

需求：Python 3.8+、Linux 或 macOS、已安裝 Claude Code。

## 語言

介面支援**繁體中文 / English / 日本語**。啟動時自動偵測 `LC_ALL` → `LC_MESSAGES` → `LANG`
（`zh*` → 中文、`ja*` → 日本語、其餘 → English），也可以：

```bash
./claude-sessions.py --lang en      # 只影響本次執行
./claude-sessions.py --lang auto    # 清除已存偏好，回到自動偵測
```

**永久切換請在 TUI 按 `L`**（循環 中文 → English → 日本語），選擇存進
`~/.config/claude-sessions/config.json`（遵循 `XDG_CONFIG_HOME`）。

`--lang` 刻意**不寫入設定**——命令列旗標應該只作用於這一次；
一個為了臨時看看而下的 `--lang ja` 不該永久改掉你的預設。
`--help` 的說明文字也會跟著語言切換。

```
 claude-sessions  ·  Claude Code 2.1.234   3/3 sessions   1 running   retention 3650d
      session   Name                             Source      Size  Msgs Last seen
 ▾ /home/liuken/work/my-app                      2 session(s)  5270 KB   1 running
 ●     78bd1ada  Refactor auth module            cli        5254K  1685    7s ago
```

## 主題

內建 9 種配色，**預設 `ncurses`**（白字黑底的經典外觀）。若想完全不上色、讓終端機自己的配色透出來，選 `default`。

每個主題都自帶背景色——只給前景的話，淺色主題的深色文字套在深色終端機上會看不見。
所有主題的「文字/底」「游標列」「表頭/底」三項對比都在 **2.5:1 以上**（依 xterm-256 索引實算亮度）。

| 主題 | |
|---|---|
| `ncurses` | **預設**——ncurses 經典外觀（白字黑底 + 基本 8 色，16 色終端機即可） |
| `default` | 透明（完全不上色，用你終端機的配色） |
| `solarized-dark` / `solarized-light` | Solarized（淺色那組給淺色終端機） |
| `gruvbox` · `nord` · `dracula` · `one-dark` · `monokai` | 常見深色主題 |

```bash
./claude-sessions.py --theme list      # 列出全部
./claude-sessions.py --theme nord      # 只影響本次執行
```

TUI 裡按 **`T`** 循環切換並存檔（與 `L` 同一個設定檔）。
主題替六個語意角色上色：上下面板、游標列、次要文字、以及三個狀態記號
（`●` 執行中、`▪` 背景出身、`⚙` 有 job）。終端機不足 256 色時自動退回不上色。

## 用法

```bash
./claude-sessions.py                        # TUI
./claude-sessions.py --list                 # 非互動列出（可管線處理）
./claude-sessions.py --json                 # JSON 輸出
./claude-sessions.py --orphans              # 殘留程序與孤兒 job
./claude-sessions.py --cwd my-app           # 只列 cwd 含關鍵字的
./claude-sessions.py --entry sdk-cli        # 只列 claude -p 產生的
./claude-sessions.py --cleanup-days 3650    # 設定 transcript 保留天數
./claude-sessions.py --lang en              # 介面語言 zh / en / ja
./claude-sessions.py --theme nord           # 配色主題（--theme list 看全部）
```

非 TTY（管線、重導向）時自動退回 `--list`。

### TUI 按鍵

| 鍵 | 作用 |
|---|---|
| `j`/`k`、`↑`/`↓`、`PgUp`/`PgDn`、`g`/`G` | 移動 |
| `Enter` | **在此終端機開啟**：未執行→`claude -r`，背景執行中→`claude attach`；離開後回到清單 |
| `n` / `N` | 在選中 session 的目錄開新 session／**開新但完全不留紀錄** |
| `i` | 詳細資料（含刪除會動到的完整路徑、距自動刪除天數、job 資訊）。**殘留檢視**與**分組標題列**上也能按——依列的種類顯示程序／job／空 project／整個 project 的欄位 |
| `Space` / `a` | 選取／全選（分組標題列上按 `Space` 選整組） |
| `Tab` / `←` `→` | 切換分組／平鋪檢視（**預設分組**）／收合展開 |
| `/` | 搜尋名稱、UUID、cwd（支援中日韓輸入） |
| `Esc` | 階梯式：先清搜尋 → 再清選取 → 都沒有才離開 |
| `d` | 刪除 session（**連按兩次**確認，支援批次） |
| `K` | 停止：背景走 `claude stop`（保留對話），互動送 SIGTERM |
| `R` | 清除 job（`claude rm`，**連按兩次**，對話不受影響） |
| `P` | **清空整個 project**：分組檢視中游標停在群組標題列上（連同底下所有對話），或殘留檢視中的空 project。**兩段確認**，見下 |
| `y` | 複製 UUID（OSC 52，SSH／tmux 下都能進本地端剪貼簿） |
| `c` | 修改 `cleanupPeriodDays` |
| **`L`** | 循環切換介面語言（中文 → English → 日本語，選擇會記住） |
| **`T`** | 循環切換配色主題（9 種，選擇會記住） |
| `o` / `r` / `q` | 殘留檢視／重新掃描／離開 |

### 狀態欄（三格，彼此獨立）

| 顯示 | 意義 |
|---|---|
| `●` | 執行中（`claude agents` 裡有 pid） |
| `▪` | 背景出身（transcript 裡 `sessionKind == "bg"`）——即使程序早已結束仍會顯示 |
| `⚙` | 有 job（`~/.claude/jobs/<id>/`），按 `R` 可清除 |

### 來源欄

transcript 裡的 `entrypoint`，也就是這條對話是**從哪裡開的**：

| 顯示 | 原值 | 意思 |
|---|---|---|
| `cli` | `cli` | 終端機直接跑 `claude` |
| `vscode` | `claude-vscode` | VS Code extension |
| `sdk` | `sdk-cli` | `claude -p`（headless）留下的 |
| `-` | 無 | transcript 沒記（很舊的或特殊路徑） |
| 其他 | 原樣截斷 | 未知的新值不會被硬塞進上面的分類 |

完整原值在 `i` 的詳細面板裡。

## 刪除做了什麼

只刪 `<uuid>.jsonl` 會留下孤兒。本工具清理所有以 sessionId 命名的位置（不存在者自動略過）：

```
<project>/<uuid>.jsonl / .ccr-tip.json / .precompact.json / <uuid>/
~/.claude/file-history/<uuid>/     ~/.claude/session-env/<uuid>/
~/.claude/tasks/<uuid>/            ~/.claude/todos/<uuid>*
~/.claude/debug/ security/ telemetry/ 的對應檔
~/.claude/jobs/<id>/               （比對 state.json 的 sessionId，非猜目錄名）
~/.claude/plans/<slug>.md          （僅在沒有其他 session 共用該 slug 時）
~/.claude/history.jsonl            該 sessionId 的行（備份帶時間戳，見下）
```

**不碰 project 本身**——`~/.claude/projects/<encoded-cwd>/` 這個目錄、它底下的
`memory/`（project 層記憶，跨 session 共用）、以及 `~/.claude.json` 裡該 project
的條目（信任狀態、`allowedTools`）都不屬於任何單一 session，刪 session 不該順手
決定它們的去留。所以刪光一個 project 的 session 之後，會留下一個空目錄。

那個空目錄會列在**殘留檢視（`o`）**裡，按 `P` 清除——實際動作交給官方的
`claude project purge -y <cwd>`，因為它連 `~/.claude.json` 的條目和 `history.jsonl`
裡該 project 的 prompt 一起處理，手改那個檔的風險遠高於呼叫它。
同 `K` 用 `claude stop`、`R` 用 `claude rm` 的取捨。

### ⚠️ `P` 也能清掉「還有對話」的 project

分組檢視（`Tab`）中把游標停在**群組標題列**上按 `P`，會連同該 project 底下**所有對話**
一起清掉。這是全工具最危險的動作，所以確認流程比 `d` 更重：

0. ⚠️ **官方 `purge` 對路徑是遞迴的**——對 `/Users/you` 按下去，家目錄底下**每一個**
   project 都會被刪。確認畫面會把這些「連帶被刪的 project」單獨列出來，
   而備份是照官方 `--dry-run` 列出的**每一個目錄**做的，不是只備份你選的那一個
1. **有任何 session 執行中就直接拒絕**（含連帶被刪的 project 裡的），要先按 `K` 停止
2. 第一次按 `P` 跳出全螢幕清單——**列出每一條會被刪的 session 名稱**
   （只顯示數量的確認曾經害人刪錯 12 條對話），並貼上官方
   `claude project purge --dry-run` 的**原文輸出**，要刪什麼由官方指令自己講
3. **第二次按 `P` 才動手**；按其他任意鍵取消

實際刪除分兩段，共用同一個回收桶目錄：session 走本工具的完整清理（含回收桶與
manifest），project 層的條目與 `memory/` 交給官方 `purge`。分兩段是因為兩邊涵蓋範圍
不同——`purge` **不含** `todos/`、`session-env/`、`jobs/`、`plans/` 等，單獨用會留下孤兒。

這三個性質（一按只確認、二按才執行、執行中則拒絕）都寫成了自動化斷言，
而不是靠讀程式碼確認。

⚠️ `purge` **沒有回收桶、而且會連 `memory/` 一起刪**，所以本工具會先把 project
目錄與 `history.jsonl` 複製進自己的回收桶再交出去。`~/.claude.json` 的條目**不備份**：
那底下可能有 MCP 的 `env` 機密，不該被複製到另一個檔案裡——代價是下次進那個目錄
要重新回答信任對話框。

目錄名對非英數字元是**不可逆**的（`/home/liuken/LiuKen/日文` → `-home-liuken-LiuKen---`），
而 `purge` 需要原始路徑，所以還原是拿 `~/.claude.json` 的 projects 鍵逐一編碼回去比對；
撞名或查無此鍵時不猜，直接顯示訊息請你自己下指令。

### 回收桶（刪除可還原）

刪除**不是 `unlink`，而是搬到 `~/.claude/.trash/<時間戳>/`**，保留相對 `~/.claude` 的目錄結構，
外加一份 `manifest.json`（記錄每條 session 的 UUID、名稱、cwd、搬走的路徑）與
`history-removed.jsonl`（被移除的 prompt 歷史行）。

```bash
./claude-sessions.py --trash              # 列出回收桶內容
./claude-sessions.py --restore 20260818-181547   # 整批還原（含 history 行）
```

回收桶目錄不會自動清除——確認不需要了再自己刪。

### 安全機制

- **刪除前列出將被刪除的 session 名稱**（不只是數量）與路徑數、`history.jsonl` 命中行數，且 `d` 要連按兩次
- **刪除可還原**——搬到回收桶而非直接 unlink
- **拒絕刪除執行中的 session**——程序還在寫檔時刪掉會讓狀態脫節
- **拒絕停止自己所在的 session**（用 `CLAUDE_CODE_SESSION_ID` 與祖先 pid 雙重判斷）
- `busy` 狀態的 session 停止前需連按兩次
- 改寫 `history.jsonl` 前備份，**備份檔帶時間戳**，連續刪除不會互相覆蓋
- 批次刪除時 `history.jsonl` **只改寫一次**，執行中者略過而非中止整批
- plan 檔只在**沒有其他 session 共用該 slug** 時才刪（fork／branch 會複製 slug）
- 啟動子程序前清掉繼承的執行期環境變數（見下）
- `P` 的備份範圍**照官方 `--dry-run` 列出的每一個目錄**，解析不到計畫就中止——
  `purge` 對路徑是遞迴的，只備份「自己算得出來的那一個」曾讓 55 條對話無備份消失
- `--restore` 只收回收桶裡的**目錄名**，不收路徑——`Path("/a/b") / "/abs"` 會整段取代，
  曾因此把家目錄 23 萬個檔案搬進 `~/.claude`

### ⚠ 順帶擋掉的一個坑

Claude Code 開出來的 shell 帶著 `CLAUDE_CODE_CHILD_SESSION=1`，子程序全部繼承。
帶著它啟動**互動** session 會被當成子 session 而**關閉 transcript 寫入**——
對話照跑、額度照扣，但磁碟上零痕跡，只有啟動時一行小警告。

本工具的 `Enter`／`n` 在啟動前會清掉這些標記（保留 `CLAUDE_CONFIG_DIR` 等真正的設定），
所以從工具開出來的 session 一定會被正常記錄。手動情境可用：

```bash
env -u CLAUDE_CODE_CHILD_SESSION claude
```

## 相容性測試

本工具建立在**一批從實測推導出來的假設**上：transcript 的欄位名、`jobs/state.json` 的結構、
`claude agents --json` 的欄位、隱藏子指令是否存在、`stop`／`rm` 的行為分工……
Claude Code 一改版都可能變，所以把假設固化成可執行的檢查。

```bash
claude update && ./test-compat.py --live
```

```
Claude Code 2.1.234
上次執行 2.1.234 2026-08-18T17:02：通過 19 失敗 0 （同版本）

靜態檢查（唯讀，不花額度）
  ✓ transcript 仍有工具依賴的欄位                        必要欄位齊備
  ✓ 背景項目有 id 欄位、互動項目沒有                          背景 1 / 互動 1 筆符合
  ✓ 隱藏子指令 attach/stop/rm/logs 仍存在               四個都在
  ...
動態檢查（會派一個拋棄式背景任務，結束後自動清除）
  ✓ jobs/<id>/state.json 結構未變                   sessionId／daemonShort 對應正確
  ✓ claude stop 結束程序但保留 job                    job 保留、pid 消失，與假設一致
  ✓ claude rm 刪 job 但保留對話                       job 已刪、對話完好

Claude Code 2.1.234　通過 26　失敗 0　略過 0
```

- **靜態 22 項**：唯讀 ＋ help 文字比對，不花額度、不寫任何檔
- **動態 4 項**（`--live`）：派一個拋棄式背景任務驗證 job 生命週期，結束後自動清除
- 每項失敗都附「**影響什麼功能**」，直接指出要修哪裡
- 五道防回歸斷言：**全檔未定義名稱掃描**（ast，不需 pyflakes）、
  **`--list` 三語欄位對齊**、**TUI 三語欄位對齊**、**TUI 分組標題列欄位邊界**、
  **殘留檢視類型欄不黏連**（後三者攔截 `put()`，不需 pty 或終端機模擬器）
- 一道安全閘斷言：**`P` 清 project 的兩段確認**——破壞性函式全部換成記錄器，
  驗「第一次按下去什麼都沒發生」、「確認畫面有列出名字」、「執行中會被拒絕」
- 每次執行把 Claude Code 版號連同逐項結果寫進 `test-compat-history.jsonl`，
  下次自動與「上一個不同版本」比對，只列出狀態改變的項目

```bash
./test-compat.py --history     # 列出歷次執行
./test-compat.py --no-record   # 不寫入歷史
```

離開碼 0 = 全過（SKIP 不算失敗），1 = 有 FAIL，可直接接進 CI。

## 已知風險與限制

**直接解析 transcript。** 官方文件明言 `.jsonl` 的格式是內部實作、版本間會變，
「scripts that parse these files directly can break on any release」。
本工具仍這麼做，因為官方沒有非互動的跨 project 查詢介面。降低風險的做法：

- 只讀少數穩定欄位（`cwd` / `aiTitle` / `sessionKind` / `entrypoint` / `timestamp` …），
  **不碰 `message` 內部結構**
- 每個欄位都用 `.get()` 加預設值，欄位消失只會顯示成空白，不會拋例外
- 壞行直接跳過，不中斷掃描
- **刪除功能用的是路徑規則而非 transcript 內容**，所以不受格式變動影響

升級 Claude Code 後若清單顯示異常，先跑 `./test-compat.py`。

**其他限制**

- Linux 與 macOS 皆可（程序列舉用 `ps`，不依賴 `/proc`）
- 不提供 rename——`/rename` 是往 transcript 追加紀錄，做了會讓本工具從「唯讀」變成
  「寫入官方內部格式」。改名請用 session 內的 `/rename` 或 `/resume` picker 的 `Ctrl+R`
- 介面支援 zh / en / ja；程式內的註解與 docstring 維持中文（給維護者看）

## 相關專案

- [claude-chats-delete](https://github.com/ataleckij/claude-chats-delete) —— Go 寫的 TUI，
  刪除範圍更廣（含 debug／security／telemetry／plans）。相對地它沒有 dry-run、
  不清 `history.jsonl`、也沒有「拒絕刪除執行中 session」的保護，且無非互動模式。
  兩者可並用：常態瀏覽用它，需要腳本化或謹慎刪除時用本工具。

## 授權

MIT
