# Checkpoint

最後更新：2026-12-23，基準 commit `2baaa7c`。用途是讓中斷的工作可以接續，結論請看 [README.md](README.md)。

## 已完成

| 步驟 | 指令 | 結果 |
|---|---|---|
| 既有 recovery 測試 | `uv run --frozen pytest -q tests/test_recovery_admission.py` | 21 passed |
| 既有完整測試 | `uv run --frozen pytest -q` | 258 passed、1 skipped（需要 Playwright） |
| TLC 完整矩陣 | `run.py tlc` | 78/78 如宣告 |
| 研究測試 | `pytest research/tla/tests` | 40 passed、2 xfailed |
| Seed sweep | `python_evidence.py sweep` | 227/300、296/600 凍結 |
| Starvation | `python_evidence.py starvation` | 每 10 趟晚 30 ticks |
| Conformance | `python_evidence.py conformance` | 33/33 接受 |
| Python mutants | `python_mutants.py` | 既有測試抓到 9 個中的 6 個 |

## 環境注意

根分割區幾乎全滿時，pytest 與 TLC 會因 `/tmp` 沒有空間而失敗。`run.py` 已把暫存檔放在 `.cache/mapf-splice-tla/`；直接執行 pytest 時可自行設定 `TMPDIR`。

## 尚未做

- 決定 external wait 的循環等待是否要有型別化的結果。
- 決定是否套用 stall 的兩處修正。
- 為 task-phase guard 補一個正式測試。
- 其他地圖、五台以上，以及 K=4/5 的 TLC 四車設定。
