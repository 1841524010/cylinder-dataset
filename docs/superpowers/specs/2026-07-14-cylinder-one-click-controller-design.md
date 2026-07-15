# Cylinder 数据集一键总控设计

> 历史文档：本规格已由 `2026-07-14-cylinder-6d-sobol-controller-design.md` 取代，仅保留用于变更追溯，不作为当前实现或运行依据。

日期：2026-07-14

## 目标

让仓库根目录的 `run_dataset.py` 与口腔、乳腺数据集的使用习惯一致：在 PyCharm 中不配置任何命令行参数，直接运行该文件，即可首次构建候选计划并启动受监督的全量 CST 数据集仿真；中断后再次直接运行则自动续跑。

本次只调整运行入口，不改变已经冻结的采样、CST、输出、质量检查、重试或存储定义。

## 默认行为

当 `run_dataset.py` 不带参数运行时，自动执行新的 `run` 总控流程：

1. 加载 `configs/dataset.local.yaml`；不存在时回退到 `configs/dataset.yaml`。
2. 执行关键预检：配置合法、CST 模型存在、CST Python API 可导入、数据根路径可访问。
3. 如果候选计划不存在，按照冻结定义生成一次 `candidate_plan.csv` 和 `plan_metadata.json`。
4. 如果候选计划已经存在，严格校验计划、模型哈希和实验哈希并复用；绝不自动覆盖或重新生成。
5. 调用现有 supervisor 开始全量运行；已有合格 raw 样本通过快速恢复检查后跳过。
6. 保持现有单写入者锁、事务发布、同 `A` reserve、重试上限、失败诊断和安全暂停机制。
7. 结果树 schema 尚未冻结时，首个监督子进程只运行 1 个候选；若没有产出严格合格样本则立即停止，避免连续消耗候选。

默认流程不会运行数据后处理、数据划分、归一化、模型训练或 GitHub 同步，也不会永久保存样本 CST 工程。

## 命令兼容性

新增显式命令：

```powershell
python run_dataset.py run
```

以下现有命令保持不变：

```powershell
python run_dataset.py preflight
python run_dataset.py plan
python run_dataset.py simulate --limit 1
python run_dataset.py status
python run_dataset.py inspect --candidate-id A04_sobol_0000
python run_dataset.py retry-rejected --candidate-id <ID> --reason <原因>
```

根入口在完全没有命令行参数或显式传入 `run` 时执行同一个可见总控流程；其他显式参数原样交给 CLI，避免改变已有脚本行为。

## 组件边界

- `run_dataset.py`：作为可见总控，明确展示“加载配置 → 预检 → 创建/复用计划 → 启动 supervisor”的一键流程，并继续转发显式 CLI 子命令。
- `cylinder_coil_dataset.cli`：继续提供预检、计划、状态和样本检查等子命令。
- `sampling.py`：继续负责候选计划的生成与严格验证。
- `supervisor.py`：继续负责 CST 子进程、恢复、重试和补样，不复制到根入口。

根总控只保留约一屏可读的流程编排，不复制 CST 单样本执行或 supervisor 内部实现；后续底层修复仍只有一个逻辑来源。

## 中断与进程生命周期

- supervisor 与子 Python 保持在同一控制台进程组，确保 `Ctrl+C` 同时到达两者。
- Windows 使用 `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` 管理子 Python 及其后代；IDE 强制结束总控时，操作系统关闭 Job handle 并终止对应 CST Design Environment 与 Solver。
- 子进程仍在 `finally` 中关闭当前 CST project 和 Design Environment。
- 已记录 `attempt_start/solver_start` 但没有终态的尾部尝试，以及显式 `interrupted` 尝试，恢复时不占用候选失败额度。
- 不按进程名全局结束其他 CST 会话。

## 错误与安全行为

- 预检失败：不生成计划，不启动 CST，返回非零退出码。
- 计划文件部分缺失、哈希不一致或模型已改变：停止并报告，不覆盖计划。
- 计划缺失但 raw 样本、结果树 schema 或运行日志已经存在：视为研究产物冲突，停止且不创建新计划。
- raw 数据冲突：沿用 supervisor 的冲突停止规则。
- 已有有效计划：直接续跑，不要求用户添加 `--skip-plan`。
- 用户按 `Ctrl+C` 或 IDE 停止：总控及其 CST 子进程树一起退出；再次直接运行 `run_dataset.py` 即可恢复。
- 同时启动第二个总控：运行锁拒绝第二个写入者。

## 测试与验收

新增不启动 CST 的测试：

1. 根入口无参数时等价于 `run`。
2. `run` 在计划不存在时只生成一次计划，然后调用 supervisor。
3. `run` 在计划存在时验证并复用，不调用生成函数。
4. 预检失败时不生成计划、不调用 supervisor。
5. 所有原有 CLI 子命令仍可解析。

验收标准：在 PyCharm 中直接运行根目录 `run_dataset.py`，首次自动创建冻结计划并开始受监督仿真；中断后再次直接运行，复用同一计划并从未完成候选继续。
