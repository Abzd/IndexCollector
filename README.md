# IndexCollector

周度收集**美国、中国香港、中国境内**市场新发指数与 ETF，并按 7 类整理成 Excel 明细 + Markdown 摘要。

- 第一份交付物：[信息源清单](sources/网站清单.md)（三地指数公司 / 交易所 / 监管机构，含实测状态与抓取层级）
- 机器可读源注册表：[registry.json](sources/registry.json)
- 周任务提示词：[weekly_task_prompt.md](weekly_task_prompt.md)

## 收录口径

| 项 | 约定 |
|---|---|
| 市场 | 美国 US、中国香港 HK、中国境内 CN |
| 窗口 | 每周五 18:00 回溯近 7 个自然日（含首尾）；滚动窗口按指纹去重 |
| 对象 | 仅**已正式发布**的指数、**已成立 / 已上市**的 ETF；不含拟发、获批待发、申报稿 |
| 分类 | 股票指数、固收指数、多资产指数、股票ETF、多资产ETF、固收ETF、商品及其他ETF |
| 交付 | `output/周报_YYYY-MM-DD.xlsx` + `output/摘要_YYYY-MM-DD.md` |

## 目录

```
sources/registry.json     源注册表（URL / 层级 / 限速 / 解析方式 / 启用状态）
sources/网站清单.md       人类可读的三地信息源清单
scripts/common.py         路径、窗口、HTTP（限速+重试一次）、指纹、标准记录
scripts/fetch_http.py     L1 HTTP 解析 + L2 浏览器快照解析
scripts/fetch_browser.mjs agent-browser 批量采集（单 daemon，finally close）
scripts/classify.py       7 类归类、置信度、跨周幂等去重
scripts/build_report.py   Excel 多 sheet + Markdown 摘要
scripts/run_week.py       周度编排入口
scripts/push_via_api.py  github.com 不通时经 API 复刻提交（等效 push）
data/seen.json            去重指纹库（需持久化）
data/weekly/*.json        每周结构化数据
data/raw/browser/         浏览器快照（gitignore）
output/                   周报产物
```

## 快速开始

依赖装在隔离 venv（不要全局 pip install）：

```bash
PYBASE="C:/Users/Administrator/.workbuddy/binaries/python/versions/3.13.12/python.exe"
VENV="C:/Users/Administrator/.workbuddy/binaries/python/envs/default"
"$PYBASE" -m venv "$VENV"
"$VENV/Scripts/python.exe" -m pip install -r requirements.txt
```

浏览器组件：`node -e "console.log('ok')"` 必须能执行；`agent-browser --version` 应可用（本项目在 0.27.0 上验证）。若缺 Chromium，执行 `agent-browser install`。

运行一周（2026-12-04 为窗口结束日）：

```bash
cd scripts
node fetch_browser.mjs                 # 1) 采集 L2 页面快照（可按源分批）
../<venv>/Scripts/python.exe run_week.py --date 2026-12-04 --window 7
```

`fetch_browser.mjs` 支持指定源分批执行，避免长任务被中断：

```bash
node fetch_browser.mjs cn_csindex_launch cn_sse_etf
node fetch_browser.mjs hk_hsi_notices hk_hkex_new_listings
```

所有快照齐备后可加 `--reuse` 跳过重抓。

## 抓取分层

| 层级 | 适用 | 工具 |
|---|---|---|
| L1 | 静态 HTML / 公开 JSON / XLS（SEC EDGAR、中债、国证、港交所新闻稿、SFC、东方财富、巨潮） | `requests` + BeautifulSoup |
| L2 | JS 渲染或反爬（中证指数新指数发布、上交所 ETF 之家、港交所新上市证券、恒生指数） | `agent-browser` |
| L3 | 需登录 / 付费墙 / 待验证 | 报告标「未覆盖」，不绕过 |

**不编造数据**：每条明细都带来源链接；抓取失败的源只出现在「来源健康表」，不会填充推测记录。

## Excel sheet

`明细` · 7 个类别分表 · `透视`（市场 × 类别）· `来源健康表` · `待复核清单` · `口径说明`。

## 每周自动任务

把 [`weekly_task_prompt.md`](weekly_task_prompt.md) 的内容粘贴到 WorkBuddy「自动化」面板，设为每周五 18:00。提示词自包含路径、窗口、口径、命令与失败处理。

## 代码推送

本机已为仓库配置 `credential.helper=store`，凭据保存在用户目录（**不在仓库内**），常规流程：

```bash
git add -A && git commit -m "..."
git push origin main
```

若 `github.com` 直连不稳定（代理 502 / schannel 断连），改走 `api.github.com` 的 API 通道，它把本地领先的提交原样复刻到远端分支（等效 push，并尽量保持 commit sha 与本地一致）：

```bash
PY="C:/Users/Administrator/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
"$PY" scripts/push_via_api.py --dry-run   # 先看差异
"$PY" scripts/push_via_api.py            # 正式推送
```

Token 位置：`C:/Users/Administrator/.workbuddy/credentials/github_indexcollector_pat`（或环境变量 `GITHUB_TOKEN`）。脚本不会打印 token、不会写入仓库、不会写入 remote URL。

## 已知局限

- 境内没有官方公开的「新成立 ETF 清单」CSV/API，需交易所上市清单 + 基金合同生效公告 + 证监会注册公示交叉确认。
- SFC 认可产品名录是月度口径，**认可 ≠ 上市**，因此不纳入周度明细。
- SEC EDGAR 命中多为申报稿，按口径仅作交叉确认，不收录。
- ETF.com 有 Cloudflare 反爬（403），境外部分新闻站有 Akamai / 付费墙；失败如实记录，不绕过。
- 港交所新上市表带 `*` 的日期为待上市，已排除。
