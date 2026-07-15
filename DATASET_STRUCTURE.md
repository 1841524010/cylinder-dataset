# Cylinder 数据目录结构

数据根目录由 `dataset.root_dir` 指定，当前本机配置为 `E:\数据集\cylinder-dataset`：

```text
cylinder-dataset/
├─ plans/
│  ├─ candidate_plan.csv
│  ├─ plan_metadata.json
│  └─ result_tree_schema.json
├─ raw/
│  └─ sample_000001/
│     ├─ metadata.json
│     ├─ selected_h_tree_items.txt
│     ├─ selected_e_tree_items.txt
│     └─ fields/
│        ├─ H/H_001.txt ... H_031.txt
│        └─ E/E_001.txt ... E_031.txt
├─ .staging/
└─ logs/
   ├─ diagnostics/
   ├─ simulation_log.csv
   ├─ supervisor_log.txt
   └─ simulate.lock
```

## 候选计划

`candidate_plan.csv` 是唯一候选参数表，固定包含 16384 行联合 6 维 Scrambled Sobol 候选：

- 编号：`sample_000001` 至 `sample_016384`；
- Sobol 维度顺序：`[u_R,u_A,u_rho,u_L,u_C,u_dc]`；
- seed：`42`；
- index `0–11999` 为 `main`，`12000–16383` 为 `reserve`；
- 参数顺序：`[R,A,H,L,C,dc]`；
- `A` 由 `u_A` 的四个等宽区间映射为 `4/8/12/16`。

`plan_metadata.json` 保存计划 schema、计划哈希、模型哈希、实验哈希、维度顺序、seed、候选数、有效目标、编号格式和 SciPy 版本。计划生成后被冻结；运行器不会静默覆盖或重建。

## 正式样本

每个严格有效样本发布为 `raw/sample_xxxxxx/`。其 `metadata.json` 保存：

- 数据集单位参数 `[R,A,H,L,C,dc]`；
- 实际写入 CST 的参数，其中 `C` 从 pF 转为 F；
- Sobol seed、全局 index、六个单位坐标和 main/reserve 身份；
- 模型、实验和运行配置 SHA-256；
- 31 路 H-field 与 31 路 E-field 的精确结果树路径；
- 62 个频谱文件清单、尺寸、统计量和严格 QA 结果；
- 尝试编号、开始/完成时间与可获得的 CST 版本信息。

样本必须通过求解、导出、频率轴、数值、维度、结果树和 metadata 一致性检查，才会从 `.staging` 原子发布到 `raw`。

## 运行状态

- `.staging`：当前未提交尝试的临时目录；中断后不计为有效样本。
- `logs/simulation_log.csv`：阶段事件、尝试、重试、拒绝、中断和基础设施故障记录。
- `logs/supervisor_log.txt`：总控摘要和停止原因。
- `logs/diagnostics/`：失败样本的小型诊断信息。
- `logs/simulate.lock`：防止两个写入者同时运行。
- 代码仓库内 `.runtime/`：临时 CST 工程副本与运行时文件，不属于数据集。

运行器不会为每个样本永久保存 CST 工程。全局严格有效样本数达到 12000 时完成；四个 `A` 的数量只用于监控和最终报告。
