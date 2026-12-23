# MAPF Splice × TLA+：審閱指南

> **這份研究的對象是 v0.1.0（`2baaa7c`）。** 主程式之後已經改過，所以這裡的腳本會先把
> 那個版本解到 `.cache/v0.1-baseline`，並只對它執行（見 `baseline.py`）。文中的建議修正（stall）已不需要：新核心沒有終止性的 stall 狀態。

這是研究筆記，不是架構文件；產品範圍與設計仍以 `docs/` 為準。沒有修改任何 production code。

## 第一頁：十分鐘版

**問題。** 一部分機器人能否整組換掉計畫，再透過一般的共用交通權限恢復行駛，同時讓另一台機器人繼續工作？

**答案。** 在檢查過的有限情境裡，換計畫與共用道路都是安全的。但「換完之後一定走得完」不成立，它取決於 R4 接下來往哪裡走。

### 最重要的發現：external wait 常常不是暫時的

用 `compact-four-robot` 的初始任務，加上 repo 自己的任務產生器（K=3，釋出到 tick 40）：

- 300 個 seed 裡，**227 個**的第一次 R1–R3 recovery 永遠沒有完成。
- 這 227 次全都遇到 external wait；300 次裡沒有任何一次是「等過之後才完成」。
- 放寬到 K=3/4/5 與隨機初始任務的 600 次執行，第一次 recovery 遇到 external wait 的有 286 次，其中 258 次凍結、28 次完成。

「凍結」指連續 60 ticks 沒有任何 action 開始或完成。前 300 次在那之後也不會再有新任務，狀態因此固定不變。

原因是 R1 與 R4 互等：各自想要的下一格，都被對方佔著。沒有碰撞，也沒有違反 reservation，只是誰都不會再動。文件已聲明不保證 liveness，也不會開第二個 incident，所以這不是違反承諾的 bug。但 [local-scoped-recovery…md §6](../../docs/architecture/local-scoped-recovery-with-active-nonparticipants.md) 把 external wait 寫成 *temporary external block*，對這些執行來說並不成立。

**它改變的決定：** 不要把 external wait 一律當成可重試的等待。全部靜止時，把 non-participant 也放進去找一次循環等待，就能立刻給出有型別的結果。目前要等 lifelong 工具的 120 ticks 逾時，而且只得到 `no-progress-timeout`，沒有原因。

```bash
uv run --frozen pytest -q research/tla/tests/test_traffic_counterexamples.py -k "mutual_wait or timeout"
```

### 具體時刻：tick 25 各拿一段路，tick 26 互相擋住

下表是 TLC 找到的反例 `L-hero-next`。TLC 不知道任何 seed，只知道「R4 可能在某個 tick 拿到這個任務」；它找到的 77 個對齊狀態，與真實的 seed 1 執行**逐一相同**。

| Tick／phase | TLA+ action | Python | R1（recovery, v3） | R4（一般任務, v3） |
|---|---|---|---|---|
| 25 一般 admission | `AdmitNormal` | `admit_normal_batch` | 在 (11,8)，還沒有權限 | 在 (11,15)，權限延長到 (11,12) |
| 25 recovery admission | `AdmitRecovery` | `admit_recovery_group` | 拿到 (11,9)–(11,11) | 不變 |
| 26 一般 admission | `AdmitNormal` | 同上 | 持有 (11,11) | 要 (11,11)，**被拒** |
| 26 recovery admission | `AdmitRecovery` | 同上 | 要 (11,12)，**被拒**，記為 external wait | 持有 (11,12) |
| 28 completion | `Complete` | `_complete_due_actions` | 到 (11,11)，權限用完 | 到 (11,12)，權限用完 |
| 之後每一 tick | 六個 phase 循環 | 每 tick 一筆 external wait | 不動 | 不動 |

tick 25 的兩次授權各自都合法，兩段路也不重疊；問題是它們正面相對。被違反的性質是 `EventuallyCompleted`，沒有任何安全性質被違反。`DeadSet` 在 tick 28 的 completion 之後首次包含 {R1, R4}。

把優先序反過來（recovery 先）並不能解決這個案例，因為問題在兩條固定路徑相對，不在誰先拿。

### 從一個 Python tick 到 regression test

1. **Python tick。** `DeterministicSimulator.tick` 固定依序執行 completion、release、任務推進、一般 admission、recovery admission、start、install。
2. **`Init`。** 真實執行在 tick 18、install 之前的 snapshot，由 [instances.py](instances.py) 匯出。R1–R3 靜止，R4 正在執行 v2 的 action 18。
3. **`Next`。** 每一步就是一個 phase。模型只放開兩件事：R4 何時拿到下一個任務，以及每個 action 花 1 或 2 ticks。
4. **Invariant。** 例如 `SingleOwner`：任兩筆 claim 若指向同一資源，就必須屬於同一份計畫。ledger 用關係表示，重複授權會留下兩筆，不會被覆蓋掉。
5. **TLC trace。** TLC 列舉這兩種選擇的所有組合。四車案例共 117,899 個不同狀態，全部查完。
6. **Regression test。** 把反例裡「任務何時出現、action 多長」兩項資訊交給真實 simulator，其餘都由真實程式算出，再逐狀態比對。

一次 simulation 只走其中一條路。checked-in 執行裡 R4 在 tick 20 就完工，只和 recovery 重疊 2 ticks，因此從未遇到 external wait。

### 結果總表

TLC 確實執行了：78 個設定全部得到事先宣告的結果，整組約 1 分鐘。逐項的狀態數、深度與時間在 [results/RESULTS.md](results/RESULTS.md)。

| 類別 | 結果 | 說明 |
|---|---|---|
| Baseline | 12 個全部查完，無違反 | 兩車、加入 R4、四車、K=1/2/3、既有 external-block fixture |
| Reachability probe | 18 個都找到見證 | 故意違反的探針，**不是缺陷**。涵蓋安裝、拒絕、重試後完成、互相競爭、完成 |
| Mutation：被抓到 | 16 個 | 各自違反指定的性質 |
| Mutation：存活 | 9 個 | 每一個都查了原因，見下方 |
| Progress | 17 個 | 通過與反例都有，見「進度」一節 |
| Robustness | 6 個 | 注入目前 runtime 不會發生的事件，單獨標示 |
| Python 測試 | 40 passed、2 xfailed | 2 個 xfail 是 stall 問題的 regression test |
| Trace conformance | 33/33 段真實 incident 被接受，共 7,215 個對齊狀態 | 竄改過的 trace 會在竄改處被拒 |

**由建模直接得到、不能算發現的保證：** Model B 的安裝是單一步驟（由 Model A 負責檢查）；同一 tick 內沒有其他人插隊；位置只在 completion 改變；R4 只走事先給定的路線。

### 三個最值得你挑戰的假設

1. **擋路的 non-participant 最後會離開。** [simulation.py](../../src/mapf_splice/simulation.py) `_admit_recovery` 只要看到 `result.has_external_block` 就不判定 stall。上面的數據顯示這常常不成立。
2. **從 confirm 到 install 之間不會有別的事發生。** 這來自 `tick()` 的呼叫順序，不是 guard。若 solver 改成跨 tick 或非同步，`commit_recovery_splice` 的檢查就會變成唯一防線，其中 task-phase 檢查沒有備援，也沒有既有測試。
3. **R4 的行為範圍夠有代表性。** 四車模型裡 R4 只有一個後續任務（P4→D1），action 只有 1 或 2 ticks，地圖只有一張（`instances.py` 的 `task_legs`）。換一條路線，安全結論就需要重跑。

### 建議

- **放進 pytest：** `test_traffic_counterexamples.py` 與 `test_splice_boundary.py`。它們不需要 Java，約 4 秒。後者補上既有測試漏掉的三個 commit guard。
- **用 TLC 檢查：** 改動 tick 順序、admission 優先序、install guard，或要支援非同步 solver、多個 incident 之前，先改 model 再改程式。
- **CI：目前不建議。** 執行時間不是問題（quick 的 TLC 部分約 5 秒）。理由是沒有找到安全缺陷，既有 pytest 已抓到 9 個對應 mutant 中的 6 個，其餘 3 個用便宜的 pytest 就能補。真正的成本是 model 走樣：這次我的 model 就錯了三處，見「我猜錯的地方」。等開始做非同步 solver 或多 incident 時再加。

---

## 重現

都從 repo root 執行。第一次先安裝工具（固定版本、檢查 SHA-256，放在已被 gitignore 的 `.cache/`）：

```bash
uv run --frozen python research/tla/run.py setup
```

快速重現（17 個 TLC 設定加上全部研究測試，約 20 秒）：

```bash
uv run --frozen python research/tla/run.py quick
```

全部檢查（約 3 分鐘）：

```bash
uv run --frozen python research/tla/run.py all
```

runner 會區分「如預期違反指定性質」、`WRONG_VIOLATION`、`UNEXPECTED_PASS`、`TIMEOUT` 與 `TOOL_ERROR`；只有與宣告完全一致才算 ok。

## 哪些保證來自哪裡

| 來源 | 保證 | 證據 |
|---|---|---|
| 明確的 guard | 舊 proposal 或過期事實不會被安裝；失敗不改變世界、不消耗版本 | `A-late` 通過；移除 guard 後的反例 |
| 明確的 guard | 不碰撞、不對向搶同一條 edge、不越過他人的 claim | `B-hero-next`；`B-mut-bypass-*` 被抓到 |
| Tick 順序 | 目前流程中 proposal 一定是新的 | `A-mut-all-freshness`：拿掉全部 freshness guard 仍查無違反 |
| Tick 順序 | checkpoint 只會看到整組舊或整組新 | `A-base`；`A-observe-inside` 顯示兩次指派之間的觀察者會看到不一致 |
| 對未來交通的假設 | recovery 會完成 | `L-hero`、`L-spur` 通過；`L-hero-next`、`L-hero-shuttle` 反例 |

## 問題 A：過期或不完整的 proposal 會不會被看見？

在檢查過的範圍內，目前的單執行緒 runtime 不會。Model A 把 `replace_plan_group` 拆成逐台暫存與兩次指派，再檢查「觀察者最後看到的畫面」，所以 atomicity 是被檢查的，不是被定義的。

**哪個 guard 是關鍵？** 拿掉一個 guard，並允許 proposal 延遲送達、發生一次意外改動：

| 移除的檢查 | TLC | 既有 pytest |
|---|---|---|
| version | 存活：`replace_plan_group` 會再擋一次 | **沒抓到** |
| position | 存活：同上 | **沒抓到** |
| quiescence／reservation | 存活：同上 | 沒做這個 mutant |
| **task phase** | **被抓到，沒有第二層** | **沒抓到** |
| proposal identity 加上 incident ref | 存活：兩者都拿掉，version 檢查仍會擋 | 抓到（只移除 identity） |
| 所有「舊 proposal」防護 | 被抓到：R1–R3 從 v4 退回 v3，接著 `record_install_success` 拋例外 | 沒做這個 mutant |
| 直接改 live 資料，但仍先完整驗證 | 存活：會失敗的情況在寫入前就排除了 | 沒做這個 mutant |
| 驗證移到逐台寫入時才做 | 被抓到：R3 失敗時 R1、R2 已改 | 沒做這個 mutant |

「既有 pytest」欄是把同樣的改動套在 `src/` 的暫存副本，再跑 239 個既有測試（不含網頁、影像與文件類）。未修改的副本全部通過。

**`replace_plan_group` 與 `record_install_success` 之間。** 第二個呼叫會檢查 incident 狀態與版本，不符就拋 `DomainError`。這兩項在同一次呼叫中都已驗證過，所以目前到不了。若硬是注入例外，世界已是 v3，controller 仍停在 `PROPOSAL_READY`（測試 `test_interruption_between_publish_and_bookkeeping_is_a_probe`）。

另外要分清楚兩種「發布」：`replace_plan_group` 發布的是計畫；ledger 的 `_publish_recovery_grants` 發布的是通行權限，之後每一 tick 都可能發生。

## 問題 B：恢復後能否安全共用道路？

**安全性：** 所有 baseline 都查完，沒有違反。

**依賴關係保護的是進度，不是碰撞。** 移除所有 cross-robot dependency 檢查後，`B-mut-no-deps-physical` 仍沒有碰撞，因為 ledger 與佔用格已足夠。但兩車案例會自己卡死（`B-mut-no-deps-progress`）。同一個 mutant 在四車參考案例上完全看不出來，狀態數一模一樣，可見參考案例不足以驗證這件事。真實 Python 還多一道：`WorldState.validate` 會檢查執行中的 action 其依賴已完成。

### Stall 只維持一個 tick（robustness 發現）

文件說 `ADMISSION_STALLED` 是 terminal。實際上下一個 tick，`DeadlockController.refresh` 拿**安裝前**的版本比對，誤判為計畫已換，於是釋放 incident，並把 R1–R3 的 v3 計畫交給一般 admission。

- **可達性：** 進入 stall 需要沿用既有測試的人工竄改 dependency。900 次 seeded 執行中發生 0 次，所有合法設定的 `StallUnreachable` 也都成立。
- **為何既有測試沒抓到：** `test_zero_authority_zero_grant_stalls_without_retry` 只數 recovery-admission 事件，沒有檢查 incident 是否還在。
- **最小修正（未套用）：** `deadlock.py` 的 `refresh` 與 `is_executing_recovery_plan` 兩處，都要在已有 `installed_plan_versions` 時改用它。只改 `refresh` 不夠，v3 計畫仍會流進一般 admission。以 monkeypatch 套用後，既有測試仍為 258 passed、1 skipped。
- **Regression test：** `test_stall_is_terminal.py`，目前標為 strict xfail，修好後會提醒移除標記。

```bash
uv run --frozen pytest -q research/tla/tests/test_stall_is_terminal.py --runxfail
```

### 進度

這裡的 fairness 只有一條：tick 迴圈會繼續跑（`WF_vars(Next)`）。沒有假設任何人一定拿得到權限。

| 情境 | 結果 |
|---|---|
| R4 做完就停在不擋路的地方 | 所有 1/2-tick 排程都會完成（`L-hero`） |
| 擋路者真的離開（既有 fixture） | 會等待、重試、完成（`L-spur`、`L-pair-visit`） |
| R4 拿到對向任務 | 永久互等，**真實可達**，等同 seed 1（`L-hero-next`） |
| R4 停在 recovery 路線上 | 永久等待 idle robot（`L-parks`） |
| R4 不停來回 (13,16)↔(12,16) | **starvation**：TLC 給出 18 步、共 3 個真實 tick 的循環（`L-hero-shuttle`） |
| 同上，改成 recovery 先 admission | 會完成（`L-hero-shuttle-recovery-first`） |

**Starvation 是人工情境。** repo 的產生器不會產生這種任務序列。在真實 simulator 上，R4 多跑 10 趟，recovery 就晚 30 ticks（10、20、40 趟分別在 tick 53、83、143 完成）。若 R4 最後停在 R1 的終點，做完任務後 recovery 仍不會完成。

**循環等待可以準確判定。** 在檢查過的設定裡，`DeadSet` 一旦出現就不會消失（沒有誤報），而且四車案例中每個未完成的執行都會落入它（沒有漏報）。它看不到 idle robot 擋路的情況（`L-parks-detected`）。

## 每條重要 trace 的分類

| Trace | 分類 |
|---|---|
| R1／R4 互等 | 目前 Python 可達。純 API 重現：checked-in 設定改成 seed 1、釋出到 tick 40 |
| R4 來回造成 starvation | 目前 Python 可達，但需要人工任務序列 |
| Stall 一個 tick 就消失 | 機制在目前 Python，起始狀態只能人工製造 |
| 舊 proposal 在第二個 incident 出現 | 被現有 guard 擋下（`INCIDENT_MISMATCH`，在真實執行中測過） |
| v4 退回 v3 | 只在 mutant 中 |
| 兩次指派之間看到不一致 | 只在加入額外觀察者時；目前 runtime 不會 |
| K=1、K=2 的結果 | 抽象範圍較廣；scenario 只接受 K=3 到 5 |

## 對照表

「挑戰」欄是推翻該列最快的方法。

| 要求 | Python | 觀察點 | TLA+ | 性質 | 抽象 | 挑戰 |
|---|---|---|---|---|---|---|
| 整組換計畫 | `WorldState.replace_plan_group` | `after-recovery-install` | `StageOne`、`SwapRobots`、`SwapPlans` | `AllOrNothing`、`SuccessContract` | 計畫內容只用標籤 | 換計畫中途加觀察者 |
| 拒絕不留痕跡 | `commit_recovery_splice` | 同上 | `Check`、`Fail` | `RejectionContract` | 失敗診斷不算狀態 | 新增會改世界的檢查 |
| 只裝目前的 proposal | `proposal is not active.recovery_proposal` | 同上 | `p.id # ctl.prop` | `PublishedIdentityCurrent` | 物件身分用編號 | 複製 proposal |
| 事實仍然成立 | 版本、位置、靜止、phase 檢查 | 同上 | `Reason`、`StagedReason` | `PublishedFactsFresh` | 位置與 phase 為 0/1 | 讓 solver 跨 tick |
| 依賴合法 | cycle 與缺漏檢查 | 同上 | `kind = "badDep"` | `PublishedFactsFresh` | 不展開 cycle 演算法 | 真實的 cyclic plan |
| 帳務一致 | `record_install_success` | 同上 | `Record` | `BookkeepingAgrees` | 無 | 在其中拋例外 |
| 不碰撞 | `occupied_cells`、ledger | 每個 checkpoint | `pos`、`rem` | `VertexExclusion`、`MotionExclusion` | 格子中心對中心 | 車身超過一格 |
| 權限唯一 | `CommittedReservationLedger` | `after-admission` | `ledger` 關係 | `SingleOwner`、`GrantsWereFree` | 無 | 繞過 `_conflicts_for` |
| 初始 K-window | `admit_normal_batch` | `after-admission` | `NormalScan` | `InitialWindowAtomic` | 無 | 改成部分授權 |
| Recovery prefix | `admit_recovery_group` | `after-admission` | `RecScan` | `BoundedPrefix` | 只留阻擋者的身分 | 改掃描順序 |
| 前置動作已完成 | `_start_actions` | `after-action-start` | `Eligible` | `RunningDepsDone` | 無 | 接受僅授權的前置 |
| 不受舊事件影響 | `Robot.owns_current_version` | completion | `StaleCompletion`（只注入） | `CompletionOnTime`、`CurrentOwner` | 真實迴圈沒有事件佇列 | 加入外部事件來源 |
| External 不等於 stall | `result.has_external_block` | `after-admission` | `s.ext` | `StallOnlyWhenInternal` | 無 | 內外混合的 blocker |
| Stall 是 terminal | `DeadlockController.refresh` | `after-task-advance` | `Tasks` 的 `dropped` | `StallIsTerminal`（**違反**） | 無 | 見上文 |

Preview 沒有放進 Model B，因為 `DeadlockController.observe` 在 incident 進行中會直接返回。

## 模型範圍與限制

- **起點：** 真實執行 tick 18、已確認且靜止的 snapshot。偵測、containment、confirm 與 solver 內部都不在範圍內。
- **路線與依賴：** 由真實 solver 與 `compile_adg` 產生。`instances.py --check` 會發現走樣。
- **沒有使用** state constraint、symmetry 或 view，所以 temporal 結果不受這類縮減影響。
- **完成後停止：** incident 一解除，Model B 就停在終點狀態，不涵蓋之後的交通。
- **重複交通：** generation 只用兩個標籤循環。`CurrentOwner` 成立，表示舊標籤重用前已沒有殘留 claim。
- **Duration：** 主要設定是每個 action 任選 1 或 2 ticks，比 seeded schedule 更廣。`L-hero-next` 與 shuttle 系列固定為 1 tick。
- **兩個 model 的接口：** `SpliceContract.tla`。Model A 檢查逐步安裝是否符合它；Model B 把安裝當成一步，並檢查那一步符合它。兩者合起來沒有涵蓋「安裝中途 R4 同時動作」，因為單執行緒下不會發生。
- **Conformance 的意義：** 33 段真實 incident 的每一步都是 model 允許的步驟。這不是 refinement 證明，沒跑到的程式路徑仍可能不同。
- **沒有測：** 其他地圖、五台以上、實體煞車、K=4/5 的 TLC 四車設定（Python sweep 與 conformance 有涵蓋 K=4/5）。

## 我猜錯的地方

這些都已修正並重跑，列出來是因為它們說明了 model 走樣的風險。

1. **初始權限。** 我假設有計畫的 R4 一定拿過初始 K-window。conformance 用三段真實 trace 推翻了它，改為由 snapshot 決定。
2. **單一 guard 的重要性。** 我漏掉 `replace_plan_group` 的第二層檢查，因此高估了 version 與 position guard。補上後，只剩 task phase 是單層。
3. **Stall 的修正。** 我原以為只改 `refresh` 就夠，而 model 剛好掩蓋了另一個漏洞。實際在 Python 試過才發現需要改兩處。
4. **僅授權的前置動作。** 我預期接受它會造成碰撞，結果沒有：前一台車仍佔著或持有那一格。既有單元測試則會抓到這個改動。

## 檔案

| 路徑 | 內容 |
|---|---|
| [specs/SpliceInstall.tla](specs/SpliceInstall.tla) | Model A：安裝 |
| [specs/SharedTraffic.tla](specs/SharedTraffic.tla)、[SharedTrafficProps.tla](specs/SharedTrafficProps.tla) | Model B：共用交通與性質 |
| [specs/SpliceContract.tla](specs/SpliceContract.tla) | 兩個 model 的共同接口 |
| [specs/TraceSharedTraffic.tla](specs/TraceSharedTraffic.tla) | 檢查真實 trace 是否為 model 的行為 |
| [experiments.py](experiments.py) | 每個實驗與事先宣告的預期結果 |
| [run.py](run.py) | runner 與工具版本 |
| [bridge.py](bridge.py) | Python 與 TLA+ 之間的投影與重播 |
| [python_evidence.py](python_evidence.py)、[python_mutants.py](python_mutants.py) | seed sweep、starvation、conformance；Python 端 mutation |
| [tests/](tests) | pytest |
| [results/](results) | 本次執行的結果 |

工具：TLA+ tools v1.8.0 與 Temurin JRE 21，兩者的 SHA-256 寫在 `run.py`。
