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

 Enter 開啟   v 檢視對話   E 匯出   i 詳情   n 新開   N 新開(不留)   Space 選取   a 全選
 Tab 分組    / 搜尋   d 刪除     K 停止   R 清 job   o 殘留   L 語言   T 主題   q 離開
```

## 功能

| 功能 | 說明 |
|---|---|
| **跨 project 列出** | 一份清單看完全機所有 session；`--list` / `--json` 可腳本化，非 TTY 自動退回 |
| **檢視對話** | `v` 全螢幕瀏覽該 session 的完整往來，含每次工具呼叫的實際指令。唯讀，不接續也不算額度 |
| **匯出 markdown** | `E` 把整段對話寫成 `.md`，不覆蓋既有檔案 |
| **開啟／接續** | `Enter` 在此終端機接續（未執行走 `claude -r`、背景中走 `claude attach`），離開後回到清單 |
| **開新 session** | `n` 先問目錄（預設是游標指著的 project，`Tab` 循環已知目錄）；`N` 開新但**完全不留紀錄** |
| **刪除** | `d` 清掉該 session 的**完整 on-disk 足跡**——transcript、`file-history/`、`todos/`、job、plan、`history.jsonl` 的對應行 |
| **回收桶** | 刪除是搬進 `~/.claude/.trash/<時間戳>/` 而非 `unlink`，附 manifest。`t` 在 TUI 裡瀏覽每一批的內容、`Enter` 還原、`d` 永久刪除；CLI 則是 `--trash` / `--restore` |
| **停止與清理** | `K` 停止（背景走 `claude stop`，保留對話）、`R` 清 job（`claude rm`） |
| **殘留偵測** | `o` 找出 SSH 斷線留下的孤兒程序、以及對話已不存在的 job |
| **分組與搜尋** | 依 project 分組（預設）、`/` 搜尋名稱／UUID／cwd（支援中日韓輸入）、批次多選 |
| **保留期** | 顯示 `cleanupPeriodDays` 與每條的剩餘天數，`c` 直接改 |
| **多語言與主題** | 繁中／English／日本語自動偵測，9 種配色主題，兩者都記住 |
| **相容性測試** | `test-compat.py` 把「Claude Code 還是不是那樣」固化成 34 項可執行檢查 |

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
所有主題的**九組**前景／底色對比都由測試把關：內文 **4.0:1** 以上、游標列與底色的分界 2.0:1 以上、狀態記號 2.5:1 以上（依 xterm-256 索引實算 WCAG 亮度）。淺色主題的游標列會反白（`sel_fg`），因為近白底＋極深字在數學上做不出夠亮又讀得到的反光條。

| 主題 | 說明 |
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
| `n` / `N` | 開新 session／**開新但完全不留紀錄**。先問目錄，預設值是游標指著的那個 project，`Tab` 循環已知目錄，`Enter` 開始 |
| `i` | 詳細資料（含刪除會動到的完整路徑、距自動刪除天數、job 資訊）。**可上下捲動**（`PgUp`/`PgDn`），`j`/`k` 在**可開啟的路徑之間跳**，`Enter` 打開那個路徑看——transcript 顯示對話、目錄列出內容、文字檔顯示原文。**殘留檢視**與**分組標題列**上也能按 |
| `Space` / `a` | 選取／全選（分組標題列上按 `Space` 選整組） |
| `Tab` / `←` `→` | 切換分組／平鋪檢視（**預設分組**）／收合展開 |
| `/` | 搜尋名稱、UUID、cwd（支援中日韓輸入） |
| `Esc` | 階梯式：先清搜尋 → 再清選取 → 都沒有才離開 |
| `d` | 刪除 session（**連按兩次**確認，支援批次） |
| `K` | 停止：背景走 `claude stop`（保留對話），互動送 SIGTERM |
| `R` | 清除 job（`claude rm`，**連按兩次**，對話不受影響） |
| **`v`** | **瀏覽這條 session 的對話**（全螢幕、唯讀、不接續也不算額度）。`j`/`k` 捲動、`g`/`G` 頭尾、`e` 匯出、`q` 返回 |
| **`E`** | **匯出成 markdown**（路徑走同一套輸入列，不覆蓋既有檔案） |
| `y` | 複製 UUID（OSC 52，SSH／tmux 下都能進本地端剪貼簿） |
| `c` | 修改 `cleanupPeriodDays` |
| **`L`** | 循環切換介面語言（中文 → English → 日本語，選擇會記住） |
| **`T`** | 循環切換配色主題（9 種，選擇會記住） |
| **`t`** | **回收桶檢視**：列出每一批刪除（時間、幾條 session、大小）。`i` 看內容、`Enter` 還原（連按兩次）、`d` 永久刪除（連按兩次） |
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
~/.claude/plans/<slug>.md + <slug>.workshop.md   （僅在沒有其他 session 共用該 slug 時）
~/.claude/history.jsonl            該 sessionId 的行（備份帶時間戳，見下）
```

**不碰 project 本身**——`~/.claude/projects/<encoded-cwd>/` 這個目錄、它底下的
`memory/`（project 層記憶，跨 session 共用）、以及 `~/.claude.json` 裡該 project
的條目（信任狀態、`allowedTools`）都不屬於任何單一 session，刪 session 不該順手
決定它們的去留。所以刪光一個 project 的 session 之後，會留下一個空目錄。

### 本工具不提供 project 粒度的刪除

要清掉整個 project（那個空目錄、`memory/`、`~/.claude.json` 的條目、`history.jsonl` 裡
該 project 的 prompt）請自己下官方指令：

```bash
claude project purge --dry-run <cwd>   # 先看要刪什麼
claude project purge <cwd>
```

⚠️ **`purge` 對路徑是遞迴的**：給它 `/Users/you`，家目錄底下**每一個** project 都會被刪，
而且它**沒有回收桶**。務必先看 `--dry-run` 列出的每一行 `dir:`。

本工具曾經提供這個功能（按 `P`），因為備份範圍沒跟上那個遞迴行為而造成實際的資料損失，
**已整個移除**。這類「不可逆、範圍難以預估」的動作交給官方指令、由使用者自己確認，
比包一層看起來很安全的介面更安全。`o` 也因此不再列出空的 project 目錄。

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
- **不提供 project 粒度的刪除**——那是官方 `purge` 的工作，而它對路徑遞迴、沒有回收桶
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

Claude Code 2.1.234　通過 38　失敗 0　略過 0
```

- **靜態 34 項**：唯讀 ＋ help 文字比對，不花額度、不寫任何檔
- **動態 4 項**（`--live`）：派一個拋棄式背景任務驗證 job 生命週期，結束後自動清除
- 每項失敗都附「**影響什麼功能**」，直接指出要修哪裡
- 五道防回歸斷言：**全檔未定義名稱掃描**（ast，不需 pyflakes）、
  **`--list` 三語欄位對齊**、**TUI 三語欄位對齊**、**TUI 分組標題列欄位邊界**、
  **殘留檢視類型欄不黏連**（後三者攔截 `put()`，不需 pty 或終端機模擬器）
- 兩道靜態掃描斷言：**`t()` 用到的鍵都存在**（鍵是字串不是名稱，未定義名稱那道抓不到）、
  **標籤在三語都放得下欄寬**（掃全檔的 `fit(t(...), N)`，新標籤自動納入；
  欄寬若寫成解析不到的區域變數會**報出來**而不是跳過）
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
