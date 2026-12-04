# 每周五 18:00 · 新发指数与 ETF 周度采集

> 可直接粘贴到 WorkBuddy「自动化」面板；调度设为**每周五 18:00**。
> 本提示词自包含，不依赖本次对话上下文。

在 `D:\银河FICC\IndexWeekly\IndexCollector` 仓库执行本周的新发指数与 ETF 采集，并生成周报。

## 固定口径（不要改动）

- 市场：美国、中国香港、中国境内。
- 窗口：**以运行当日为结束日，回溯近 7 个自然日（含首尾）**，即 `end - 6 天 ~ end`。
- 收录对象：仅**已正式发布**的指数、**已成立 / 已上市**的 ETF；拟发、获批待发、SEC 申报稿、港交所带 `*` 的待上市日期一律不收录。
- 分类 7 类：股票指数、固收指数、多资产指数、股票ETF、多资产ETF、固收ETF、商品及其他ETF。
- 每条明细必须有来源链接；抓取失败的源只写进「来源健康表」，**绝不填充推测数据**。
- 去重指纹：`sha256(市场 + 归一名称 + 代码 + 发布日)` 前 20 位；与上周重叠的条目保留在明细但标「本周新增 = 否」。
- 连接失败时**重试一次**再放弃，并在健康表记录原因。

## 环境

- Python（隔离 venv）：`C:\Users\Administrator\.workbuddy\binaries\python\envs\default\Scripts\python.exe`
- Node：`C:\Users\Administrator\.workbuddy\binaries\node\versions\22.22.2-2\node.exe`
- 浏览器：`agent-browser` 0.27.0 已全局安装；先确认 `node -e "console.log('ok')"` 能输出 `ok`。

## 执行步骤

1. 进入仓库并更新到远端最新状态：

   ```
   cd D:\银河FICC\IndexWeekly\IndexCollector
   git pull --ff-only
   ```

2. 采集 L2（JS 渲染 / 反爬）页面快照。**单个 daemon、多个 URL 复用同一会话，全部结束后必须执行 `agent-browser close`**（成功或失败都要关，避免僵尸 Chromium 进程）。若整批耗时过长，允许分成两批：

   ```
   cd scripts
   node fetch_browser.mjs cn_csindex_launch cn_sse_etf
   node fetch_browser.mjs hk_hsi_notices hk_hkex_new_listings
   ```

   说明：`wait --load networkidle` 在 SPA 上可能挂起，一律用 `load`；静态 HTML 页面不要启动浏览器。

3. 运行周度编排（不要手动指定 `--date`，让它用运行当天）：

   ```
   "C:\Users\Administrator\.workbuddy\binaries\python\envs\default\Scripts\python.exe" scripts\run_week.py --window 7
   ```

4. 产出应位于：
   - `output\周报_<运行日>.xlsx`（明细 / 7 类分表 / 透视 / 来源健康表 / 待复核清单 / 口径说明）
   - `output\摘要_<运行日>.md`
   - `data\weekly\<运行日>.json`（结构化数据）
   - `data\seen.json`（更新的去重指纹库）

5. 在回复里给出：本周记录数与新增数、按市场与 7 类的分布、3~5 条重点新发（含来源链接）、失败 / 未覆盖源清单；并把 Excel 与 Markdown 摘要作为文件交付。

6. 若 `data\seen.json` 有更新，提交并推送变更（commit message：`chore: weekly index/ETF snapshot <运行日>`）；若本机 git 无凭证，改用已授权的 GitHub 连接把文本类文件推送到 `Abzd/IndexCollector` 的 `main` 分支。

## 异常处理

- 某个源失败不影响其余源；`run_week.py` 会把失败写进「来源健康表」并继续。
- 连续 2 周失败的源，在 `sources/registry.json` 中把 `enabled` 置为 `false`，并在 `sources/网站清单.md` 标注原因。
- 新增信息源时同时更新 `registry.json` 与 `网站清单.md`，并在 `scripts/fetch_http.py` 里注册对应 parser。
