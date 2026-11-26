# cn-bill-ledger

本地解析微信、支付宝、银行卡账单，自动去重、分类、核算净支出并生成脱敏报告（可安全发给 AI 分析）。

## 第一步：导出账单，放到 `raw/` 目录

把导出后的文件（支持 `.csv` / `.xlsx` / `.zip`）全部放到项目根目录的 **`raw/`** 文件夹下（没有就新建一个 `raw/`）：

- **微信支付**：我 → 服务 → 钱包 → 账单 → 右上角「常见问题」→「下载账单」→「用于个人对账」
- **支付宝**：我的 → 账单 → 右上角「…」→「开具交易流水证明」→「用于个人对账」
- **银行卡（可选）**：银行 App 搜「交易流水 / 明细导出」，选 `.xlsx` 或 `.csv`（不补工资/房租只看日常开销可跳过）

## 第二步：运行一条命令

```bash
pip install -r requirements.txt   # 首次安装依赖
python3 finance_cli.py run        # 自动导入 raw/ + 生成报告 + 导出脱敏版
```

## 第三步：在哪里查看结果

运行完成后，直接打开对应目录即可：

- **自己看的完整报告**：`reports/all.md`（按月运行则是 `reports/2026-11.md`）
- **发给 AI 分析的脱敏文件**（已自动隐藏人名、卡尾号、单号、手机号）：
  - `sanitized/all-sanitized-report.md`
  - `sanitized/all-sanitized.csv`

---

**可选：自定义规则** — 复制 `cp rules.local.example.json rules.local.json`（已忽略不会上传 git），填好家人称呼、本地商户或调整收入阈值后，重跑 `python3 finance_cli.py run` 或 `python3 finance_cli.py recategorize` 即可。
