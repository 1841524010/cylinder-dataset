# Cylinder Supervisor 断点续跑扫描设计

日期：2026-07-15  
状态：用户已确认终端流程，待书面规格复核  
适用仓库：`E:/pycharm-code/cylinder-dataset`

## 1. 目标

让 cylinder 数据集在中断后重新运行 `run_dataset.py` 时，采用口腔和乳腺数据集的 Supervisor 恢复流程：先从计划起点扫描已有运行状态，在终端按固定间隔显示 `blocked scan` 和 `scan` 记录，找到第一个可运行候选后，再启动受监督 CST 子进程。

正常 CST 阶段现有的单进度条、阶段名称和 `严格有效数/12000` 语义保持不变。本设计不增加独立的 `Resume QA` 进度条，也不逐个打印所有已完成样本。

## 2. 参考行为

口腔和乳腺仓库的总控由 Supervisor 循环和 CST 子进程组成：

1. Supervisor 输出计划范围、chunk、暂停和 watchdog 设置。
2. 启动时按配置清理遗留的用户级 CST Design Environment 与 Solver 进程。
3. 每个监督周期先执行 blocked scan，再执行 runnable scan。
4. 扫描从当前监督起点开始；中断后重新启动时起点恢复为计划第 1 行。
5. 每检查固定数量的计划行，将进度同时写入终端和 supervisor 日志。
6. 找到第一个未完成且可运行的候选后，以固定 chunk 启动子进程。
7. 子进程使用全局进度位置显示正常 CST 阶段。

Cylinder 保留联合 6 维计划、全局 12000 个严格有效样本目标和 reserve 补样规则，不照搬口腔或乳腺的参数定义。

## 3. 启动终端

直接运行 `run_dataset.py` 后，终端先显示简洁配置：

```text
Cylinder CST dataset builder
Config : E:\pycharm-code\cylinder-dataset\configs\dataset.local.yaml
Output : E:\数据集\cylinder-dataset
Plan   : reuse E:\数据集\cylinder-dataset\plans\candidate_plan.csv
Supervisor: rows=1-16384, target_valid=12000, chunk_size=10, pause_every=50, pause_seconds=120s
```

随后显示带时间戳的 Supervisor 事件。以已有 7 个严格有效样本为例：

```text
Supervisor: 2026-07-15 16:00:00 | start rows=1-16384, target_valid=12000
Supervisor: 2026-07-15 16:00:00 | cleanup CST processes after start
Supervisor: 2026-07-15 16:00:01 | cycle=1 scan from row=1
Supervisor: 2026-07-15 16:00:02 | blocked scan completed through row=8
Supervisor: 2026-07-15 16:00:02 | scan completed through row=8
Supervisor: 2026-07-15 16:00:02 | cycle=1, launch sample_000008, start=7, limit=10
```

当已有样本超过扫描日志间隔时，每 100 行输出一次：

```text
Supervisor: 2026-07-15 16:00:10 | blocked scan checked through row=101
Supervisor: 2026-07-15 16:00:20 | blocked scan checked through row=201
Supervisor: 2026-07-15 16:00:30 | scan checked through row=101
Supervisor: 2026-07-15 16:00:40 | scan checked through row=201
```

扫描完成后沿用现有正常进度条：

```text
[    7/12000 ............................   0.1%     0.0s] sample_000008 | prepare output folder
[    7/12000 ............................   0.1%     0.3s] sample_000008 | open isolated CST project
[    7/12000 ............................   0.1%    18.9s] sample_000008 | set six parameters
[    7/12000 ............................   0.1%    19.2s] sample_000008 | solve CST
```

## 4. 恢复扫描语义

### 4.1 blocked scan

blocked scan 从监督起点按全局 Sobol index 顺序检查：

- 已发布 raw 样本是否仍满足快速恢复完整性条件；
- 是否存在不属于冻结计划的 raw、staging 或日志候选；
- 候选的重试上限、rejected 标记与事件日志是否一致；
- 是否存在需要人工处理的数据冲突。

已正确标记为 rejected 的候选属于可追溯的终止状态，扫描时跳过并允许后续 reserve 补样。遇到第一个尚未完成且可运行的候选后，结束本轮 blocked scan。只有发现状态矛盾、数据冲突或需要人工处理的未决阻塞时，才停止 Supervisor 且不启动 CST。

### 4.2 runnable scan

runnable scan 从相同监督起点按计划顺序寻找第一个可运行候选：

- 严格有效且完整发布的样本跳过；
- 中断尝试不消耗样本重试次数，可重新运行；
- 达到上限的候选跳过并按现有全局 reserve 规则继续；
- 当严格有效总数达到 12000 时结束数据集运行；
- 冻结的 16384 个候选耗尽仍不足 12000 时明确报告缺口。

找到候选后，输出 candidate ID、零基计划起点和 chunk 大小，再启动子进程。

### 4.3 恢复完整性定义

恢复扫描沿用 cylinder 的事务发布边界和 `fast_sample_complete()`，其检查范围比口腔、乳腺的简单文件存在扫描更严格：

- `metadata.json` schema 和 `status=valid`；
- sample ID、候选角色、Sobol seed/index/六维单位坐标；
- `[R,A,H,L,C,dc]`、模型哈希和实验哈希；
- 62 个输出文件存在、非空且尺寸与发布清单一致；
- 31H/31E 结果树与冻结 schema 一致。

频率轴、2001 点、NaN/Inf、全零和标准差等完整数值 QA 在样本进入 raw 之前已经强制执行。恢复扫描不重复解析全部频谱，以保持与乳腺 Supervisor 扫描相同的恢复效率。单样本人工检查仍可使用 `inspect` 命令执行完整严格 QA。

## 5. Supervisor 日志

Supervisor 消息同时写入终端和 `logs/supervisor_log.txt`，格式固定为：

```text
Supervisor: YYYY-MM-DD HH:MM:SS | message
```

终端输出包括：

- start 配置摘要；
- 启动清理及每个允许清理的进程名、返回码；
- cycle 和扫描起点；
- 每 100 行扫描里程碑；
- 不足 100 行时的最终扫描位置；
- 子进程 launch 范围；
- child 退出、超时、暂停、冲突和最终完成摘要。

完整 traceback 和样本错误仍写入诊断日志，终端只显示单行短错误。

## 6. 启动时 CST 清理边界

启动清理只针对配置允许列表中的用户级 CST Design Environment 和 Solver 图形/求解进程，例如：

- `CST DESIGN ENVIRONMENT_AMD64.exe`
- `Solver_HF_Tet_FD_AMD64.exe`
- `CSTDesignEnvironment.exe`
- `CSTStudio.exe`
- `CSTStudioSuite.exe`
- `CSTSolver.exe`
- `CSTSolverServer.exe`

不得终止 `CST_DC_Main_Controller_2026`、`CST_DC_Solver_Server_2026`、FlexNet `lmgrd/cstd` 或其他 Windows Session 0 服务。每次清理的进程名和 taskkill 返回码必须记录。正常 Ctrl+C 和 IDE 停止仍由当前 Job Object 终止本次总控创建的进程树。

## 7. 组件修改范围

### `run_dataset.py`

- 使用口腔/乳腺风格的 builder、Config、Output、Plan 和 Supervisor 启动摘要。
- 不再在 Supervisor 扫描前把快速状态直接显示成已经开始仿真。

### `supervisor.py`

- 增加带扫描起点、阶段和日志间隔的 Supervisor 恢复扫描。
- Supervisor 控制台和文件日志统一为带时间戳格式。
- 增加启动时用户级 CST 进程清理，严格限制进程允许列表。
- 保留现有全局有效目标、reserve、首样本门禁、暂停、watchdog、Job Object 和原子发布逻辑。

### 配置

增加或冻结以下运行配置：

```yaml
cst:
  supervisor_scan_log_every: 100
  supervisor_cleanup_cst_processes_on_start: true
  supervisor_cleanup_process_names:
    - CST DESIGN ENVIRONMENT_AMD64.exe
    - Solver_HF_Tet_FD_AMD64.exe
    - CSTDesignEnvironment.exe
    - CSTStudio.exe
    - CSTStudioSuite.exe
    - CSTSolver.exe
    - CSTSolverServer.exe
```

这些是运行管理设置，不改变实验哈希、采样计划或样本物理定义。

### 文档

- README 和数据集构建指南改为单一正常进度条 + Supervisor 恢复扫描示例。
- 不再描述独立 Resume QA 进度条。

## 8. 错误处理

- 计划、schema、metadata、哈希或 raw 目录冲突：扫描阶段停止，CST 不启动。
- 遗留 staging：记录后由对应候选重新运行时清理，不计为严格有效样本。
- 中断状态：不消耗样本失败额度。
- 启动清理返回非零：记录返回码；未发现对应进程时允许继续，权限错误或仍存在允许列表进程时停止并报告。
- 扫描期间 Ctrl+C：不启动子进程，保留所有数据。

## 9. 测试与验收

不启动 CST 的自动测试必须覆盖：

1. 断点重启从 row 1 开始扫描。
2. 每 100 行输出 blocked scan 和 runnable scan 里程碑。
3. 不足 100 行时输出最终扫描位置。
4. 已有 7 个完整样本时选择 `sample_000008`。
5. 中断 staging 不计为有效样本，候选仍可重试。
6. 数据冲突在 launch 前停止。
7. 启动清理允许列表不包含 Windows CST 服务和许可证进程。
8. 正常 CST 阶段进度条格式和有效数语义不变。
9. status 与 dry-run 不执行进程清理，也不启动 CST。

人工验收顺序：

1. 中断一次单样本或小 chunk。
2. 再次运行 `run_dataset.py`。
3. 确认先出现 cleanup、cycle、blocked scan、scan 和 launch 记录。
4. 确认 launch 后继续显示原有正常进度条。
5. 再次 Ctrl+C，确认本次 Python/CST 子进程树退出且 raw 数据不受损。

## 10. 影响说明

本设计只改变数据集构建的 Supervisor 恢复扫描、进程清理和终端/日志显示，不改变：

- 联合 6 维 Scrambled Sobol 计划；
- 参数范围和参数顺序；
- CST 模型、频率、边界、材料、求解器或探针；
- 严格有效样本定义和 raw 原子发布；
- 后处理、数据划分、归一化、模型训练或逆向设计。
