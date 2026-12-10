# novel-paper-radar

固定爬取小说/故事写作相关论文的元数据，每 2 小时自动更新，用于跟踪长篇小说生成、连贯性、叙事规划、LLM 写作评估等方向的研究进展。

## 数据来源与方式

公开 API，只存元数据，不下载 PDF/全文，不存摘要正文（摘要仅在内存中用于相关性打分）：

- **arXiv API**（export.arxiv.org）：关键词短语检索，按相关性取 Top 20/词，请求间隔 3 秒
- **Semantic Scholar Graph API**：同关键词 Top 20/词，含引用数
- **OpenAlex API**：同关键词 Top 20/词，含引用数

关键词：long-form story generation / long novel generation / long-form fiction generation / story generation coherence / narrative planning / story & character consistency / LLM creative writing evaluation / book generation chapters / narrative plot planning / creative writing coherence evaluation（均带 LLM/language model 限定）。

去重键：DOI → arXiv id → 规范化标题，跨源同题合并，引用数取最大值。

## 数据文件

- `data/YYYY-MM-DD/papers.csv` / `papers.jsonl`：当日去重快照（按相关性分降序，含引用数加权）
- `data/YYYY-MM-DD/summary.json`：当日汇总（总数、新增数、各源原始条数、Top10、错误）
- `data/latest.csv`：最新快照副本
- `data/seen.json`：历史见过的论文键 → 首次发现日期，用于增量标记 `is_new`

字段：标题、作者、年份/日期、论文/摘要链接、DOI、arXiv id、引用数、来源、venue、命中关键词、相关性分。

## 自动运行

GitHub Actions 每 2 小时运行 `collect.py`，有新增论文才自动提交快照（无新增不提交，避免刷屏），也可手动触发。
