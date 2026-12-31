# 橘园 · Orangery

丟一張量房圖（DXF），自動認牆、布置、選材、排水電，約一分鐘畫出整套施工圖。哪張不滿意，就在哪張上改。
全程在本機運算，圖紙不會上傳。

作者 Mr.Tangerine · CAD 自动化 2.0.0（原始碼快照 8ae218e，發布版略有刪改）

## 在 macOS 上啟動

需要 [uv](https://docs.astral.sh/uv/) 和 Python 3.14。解壓後在根目錄執行：

```sh
uv sync --frozen
uv venv --python 3.14 端到端识别/.venv
uv pip install --python 端到端识别/.venv/bin/python -r 端到端识别/requirements.lock
sh 工作台/chinotto/build_avoid.sh
.venv/bin/python 工作台/server.py --port 8780 --open
```

`build_avoid.sh` 會下載並編譯 libavoid。略過也能認圖、布置、出施工圖，但不能計算水電管線。
Windows 與 Linux 尚未測試。

## 沒有收錄的東西

- 客戶工程、公司素材庫、私有修正集：沒有素材庫時，部分家具會以簡單外框代替。
- 報價用的材料清單只是通用範例，請換成自己的：`工作台/data/quote_items.json`。
- 依賴上述資料的測試（`smoke_workbench`、`accept_tasks`、`taste_exam`、`run_bench` 等）因此無法直接執行。
- 可獨立執行：`.venv/bin/python -B 工作台/chinotto/bench/test_one_rule.py` 與 `test_workbench_state.py`。

## 授權，請先看這一段

- 其他程式與文件：CC BY 4.0，保留署名即可使用與改作，詳見 LICENSE。
- **模型（`端到端识别/` 的程式與權重）：CC BY-NC-SA 4.0**，可學習、研究與改作，不得商用，分享改作須採同樣授權。訓練來源見 `端到端识别/模型/NOTICE.txt`。
- 資料集各依原作者條款，見 DATASETS.md。

自動產生的圖紙僅供參考，施工前須由專業人員核對。本專案不附任何擔保。引用格式見 CITATION.cff。
