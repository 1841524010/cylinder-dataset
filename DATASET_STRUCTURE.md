# 数据目录结构

数据根目录由 `dataset.root_dir` 指定，当前为 `E:\数据集\cylinder-dataset`：

```text
cylinder-dataset/
├─ plans/
│  ├─ candidate_plan.csv
│  ├─ plan_metadata.json
│  └─ result_tree_schema.json
├─ raw/
│  └─ A04_sobol_0000/
│     ├─ metadata.json
│     ├─ selected_h_tree_items.txt
│     ├─ selected_e_tree_items.txt
│     └─ fields/
│        ├─ H/H_001.txt ... H_031.txt
│        └─ E/E_001.txt ... E_031.txt
├─ .staging/
└─ logs/
   ├─ diagnostics/              # 失败样本的小型结果树/错误诊断
   ├─ simulation_log.csv
   ├─ supervisor_log.txt
   └─ simulate.lock
```

## 可追溯性

`candidate_plan.csv` 是唯一候选参数表，候选 ID 形式为 `A{A:02d}_sobol_{index:04d}`。`plan_metadata.json` 保存计划哈希、模型哈希、实验哈希、参数顺序、Sobol 维度顺序、seed 和 SciPy 版本。

每个合格样本的 `metadata.json` 保存：

- 数据集单位参数 `[R,A,H,L,C,dc]`；
- 实际写入 CST 的参数，其中 `C` 的单位为 F；
- Sobol seed、索引、main/reserve 身份；
- 模型、实验和运行配置 SHA-256；
- 31H/31E 结果树精确路径与频谱文件清单；
- 频率、输出维度、基本统计量和 QA 结果；
- 开始/完成时间与可获得的 CST 版本信息。

## 有效样本定义

样本只有同时满足下列条件才会出现在 `raw`：

- 62 个预期频谱文件全部存在且非空；
- 每个文件恰好为两列数值、2001 行；
- 频率轴为 0–200 MHz、步长 0.1 MHz，误差不超过配置容差；
- 数值全部有限，H/E 均不是全零且标准差不为零；
- 结果树恰好为 31 个 H `(Abs)` 和 31 个 E `(Abs)`；
- 参数、模型哈希、实验哈希与冻结计划一致；
- 输出通过严格 QA 后写入 `metadata.json`，再原子发布。

`.staging` 和代码仓库内的 `.runtime` 只包含未提交的临时产物，不属于数据集。运行器不会为每个样本保存 CST 工程。
