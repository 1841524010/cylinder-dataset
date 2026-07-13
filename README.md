# Cylinder 超材料线圈 CST 数据集运行仓库

本仓库只负责当前阶段的候选计划生成、CST 批量仿真、原始频谱导出、逐样本参数记录、严格质量检查和可恢复运行。数据处理、数据集划分、归一化、模型训练和逆向设计暂未加入。

## 已冻结的数据定义

- 输入顺序：`[R, A, H, L, C, dc]`。
- `A ∈ {4, 8, 12, 16}`，每类目标为 3000 个严格合格样本，总计 12000 个。
- 每个 `A` 独立生成 4096 个 Scrambled Sobol 候选；seed 分别为 `42/43/44/45`。
- Sobol 维度顺序：`[u_R, u_rho, u_L, u_C, u_dc]`。
- `R=50–200 mm`；`rho=max/min` 条件采样；`H=R*rho=80–500 mm`，不裁剪。
- `L=20–50 mm`；`C=5–210 pF` 对数均匀；`dc=0.30–0.60`。
- 写入 CST 时 `C` 从 pF 转成 F，即乘以 `1e-12`。
- 频率：`0–200 MHz`、2001 点、步长 `0.1 MHz`；目标频率 `63.8 MHz`。
- 输出：31 路 H-field `(Abs)` 与 31 路 E-field `(Abs)`，不插值、不平滑、不转 dB。
- 每个样本不永久保存 CST 工程，只保存频谱、选中结果树和 `metadata.json`。

具体设计决策见 [设计规格](docs/superpowers/specs/2026-07-13-cylinder-dataset-runner-design.md)。

## 目录与本机配置

代码仓库：`E:\pycharm-code\cylinder-dataset`

数据根目录：`E:\数据集\cylinder-dataset`

本机路径放在被 Git 忽略的 `configs/dataset.local.yaml` 中。当前机器已配置；新环境可复制 `configs/dataset.local.example.yaml`。科学定义放在 `configs/dataset.yaml` 中，代码会拒绝静默改变参数顺序、采样范围、seed、频率和输出定义。

推荐在 CST 2026 可访问的 Python 3.10+ 环境运行：

```powershell
python -m pip install -r requirements.txt
```

若 `python` 未加入 PATH，可先设置一次当前终端的解释器：

```powershell
$env:CYLINDER_PYTHON = "C:\ProgramData\anaconda3\python.exe"
```

之后统一通过启动脚本执行：

```powershell
.\scripts\run_dataset.ps1 --help
```

## PyCharm 一键总控（推荐）

根目录 [run_dataset.py](run_dataset.py) 是可直接运行的总控文件。在 PyCharm 中打开该文件，不需要填写任何脚本参数，点击“运行”即可：

```text
加载本机配置
→ 执行只读预检
→ 首次自动生成候选计划，已有计划则校验并复用
→ 首个候选必须通过严格 QA 并冻结结果树；失败则立即停止，不连续消耗候选
→ 启动受监督的全量 CST 仿真
→ 中断后再次运行自动续跑
```

命令行中的等价方式是：

```powershell
python run_dataset.py
```

或：

```powershell
python run_dataset.py run
```

直接运行总控会在预检通过后进入全量仿真，不运行后处理、数据划分或训练。候选计划只会自动创建一次，已有计划绝不会被自动覆盖。

终端只显示紧凑预检和一条动态总进度，包括总有效样本数、四个 `A` 组的完成数、当前候选和当前阶段；详细事件写入数据目录下的 `logs`，不会持续刷满终端。

使用 `Ctrl+C` 或 IDE 的停止按钮中断时，总控、子 Python、CST Design Environment 和当前 Solver 由同一进程生命周期管理。正常中断通过同一控制台进程组传递；IDE 强制结束总控时由 Windows Job Object 清理所属子进程树。中断或强制停止的未完成尝试不计入候选失败额度，再次运行会自动续跑。

## 分阶段调试命令

以下命令用于首样本调试或单独检查某个阶段；正常全量运行可直接使用上述 PyCharm 一键总控。

### 1. 只读预检

不启动 CST，也不创建数据文件：

```powershell
.\scripts\run_dataset.ps1 preflight
```

确认模型、CST Python API、数据路径以及配置哈希全部正确。

### 2. 生成一次候选计划

该命令在数据根目录写入 `plans/candidate_plan.csv` 和 `plans/plan_metadata.json`：

```powershell
.\scripts\run_dataset.ps1 plan
```

正常运行不要使用 `--force-plan`。已有计划默认拒绝覆盖，以避免参数与已有结果失去对应关系。

### 3. 查看下一批但不启动 CST

```powershell
.\scripts\run_dataset.ps1 simulate --dry-run --limit 1
```

### 4. 首样本试跑

这是后续需要人工批准后执行的真实 CST 操作：

```powershell
.\scripts\run_dataset.ps1 simulate --limit 1
```

首个严格合格样本会冻结 `plans/result_tree_schema.json`。随后执行：

```powershell
.\scripts\run_dataset.ps1 status
.\scripts\run_dataset.ps1 inspect --candidate-id A04_sobol_0000
```

必须人工核对 31H、31E、`(Abs)`、2001 点频率轴、参数单位和 `metadata.json` 后，才能开始长批次。

### 5. 恢复或继续批量运行

```powershell
.\scripts\run_dataset.ps1 simulate
```

默认每个子进程处理 10 个候选；每个候选每个子进程最多尝试 2 次，跨重启最多 4 次。达到上限的候选会持久标记为 rejected，并只使用同一个 `A` 组的 reserve 补足。每累计 50 次真实 solver 启动暂停 120 秒。恢复扫描只信任已通过 QA、模型哈希和实验哈希一致的完整样本。

手工复核后重开 rejected 候选必须给出原因：

```powershell
.\scripts\run_dataset.ps1 retry-rejected --candidate-id A04_sobol_0123 --reason "已确认许可证故障，不是样本故障"
```

## 验证代码库

不启动 CST 的测试：

```powershell
python -m pip install -r requirements-dev.txt
.\scripts\run_tests.ps1
```

当前测试覆盖采样确定性、参数范围、频率轴、62 路频谱 QA、结果树分量、状态恢复和 CST 参数写入顺序。

## 安全边界

- 不连接已打开的 CST 环境；每个监督子进程新建自己的 Design Environment。
- 不修改原始 `cylinder.cst`；每次尝试只操作 `.runtime` 下的临时副本。
- 频率范围和 2001 点设置写入临时工程的 `model3d` 历史；原始模型保持不变，不做二次重采样。
- 严格 QA 通过后，样本目录才从 `.staging` 原子发布到 `raw`。
- 已存在但无法验证的 raw 目录会触发停止，不会覆盖。
- 看门狗、用户中断和总控退出只终止本次总控所属的子进程树，不按进程名全局结束其他 CST 会话。
- 仓库目前没有 GitHub remote；调试完成前不推送。
