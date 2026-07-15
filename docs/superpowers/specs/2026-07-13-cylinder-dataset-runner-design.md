# Cylinder 超材料线圈数据集运行代码库设计规格

> 历史文档：本规格已由 `2026-07-14-cylinder-6d-sobol-controller-design.md` 取代，仅保留用于变更追溯，不作为当前实现或运行依据。

日期：2026-07-13  
状态：用户已批准，等待书面规格复核  
适用仓库：`E:/pycharm-code/cylinder-dataset`

## 1. 目标

构建一个面向 `cylinder.cst` 的、可恢复且可追溯的 CST 数据集生成代码库。代码库负责生成候选计划、驱动 CST 批量仿真、导出 31 路 H-field 与 31 路 E-field 的 `Abs` 频谱、执行严格单样本质量检查、记录失败并在相同 `A` 类别内补样，直至四个 `A` 类别各获得 3000 个有效样本。

最终目标数据集规模为 12000 个严格有效样本。本阶段只建设数据集运行链路，不启动完整批跑。

## 2. 已确认的模型与需求依据

### 2.1 CST 模板

- 模板路径：`E:/pycharm-code/cylinder-dataset/cylinder.cst`
- 模板版本：CST Studio Suite 2026.2
- 工程类型：Microwave Studio，高频频域求解
- 网格类型：四面体网格
- 长度单位：mm
- 频率单位：MHz
- 激励：63.8 MHz 参考频率的左旋圆极化平面波
- 边界：X/Y/Z 六个方向均为 open
- 当前模板频率范围：0–200 MHz
- 当前模板求解器结果点数记录：1001
- 数据集运行时要求：0–200 MHz、2001 点、0.1 MHz 步长

运行代码必须在临时工程中将求解器结果点数覆盖为 2001，不得修改原始模板。

### 2.2 CST 参数

模板中已确认的参数包括：

- 可变输入：`R`、`A`、`H`、`L`、`C`、`dc`
- 固定参数：`s=0.035 mm`、`R1=40 mm`、`bg=400 mm`、`Z1=32 mm`

数据集参数顺序必须固定为：

```python
["R", "A", "H", "L", "C", "dc"]
```

单位约定：

- `R`、`H`、`L`：数据集与 CST 中均使用 mm
- `A`：无量纲离散整数
- `C`：数据集与采样计划使用 pF，写入 CST 时乘以 `1e-12` 转换为 F
- `dc`：无量纲

### 2.3 探针布局

模板最终布局为 31 个空间位置上的 E/H 配对探针：

- 31 个 H-field probes
- 31 个 E-field probes
- 共 62 个探针
- Orientation 为 `All`
- 数据集只导出结果树中的 `Abs` 分量

固定探针的最大径向坐标绝对值为 40 mm，最大轴向坐标绝对值为 32 mm，位于最小设计几何 `R=50 mm`、`H=80 mm` 内部。

## 3. 范围

### 3.1 本阶段包含

- 配置加载、合并、验证与实验定义保护
- 四个 `A` 类别的确定性 Scrambled Sobol 候选计划
- 主候选与同类补样池管理
- CST Python API 预检
- 独立临时 CST 工程的创建与清理
- 六个参数的有序写入与单位转换
- 频率范围和 2001 点线性结果采样设置
- CST 求解、结果树枚举与 `Abs` 频谱导出
- 单样本严格 QA
- 监督子进程、重试、暂停、故障分类和断点续跑
- 运行状态报告
- 不启动 CST 的自动测试
- README、数据目录说明和可复制运行命令

### 3.2 本阶段不包含

- 真实 12000 样本批跑
- 训练集、验证集和测试集划分
- manifest 冻结与训练数据清单
- 输入或输出 scaler
- PyTorch Dataset
- 模型训练、评估或逆向设计
- 自动同步 GitHub

上述后处理功能在完整仿真与 QA 完成后另行设计和实施。

## 4. 代码仓与数据目录边界

### 4.1 代码仓结构

```text
E:/pycharm-code/cylinder-dataset/
├─ cylinder.cst
├─ cylinder数据集构建指南.docx
├─ configs/
│  ├─ dataset.yaml
│  └─ dataset.local.yaml
├─ src/cylinder_coil_dataset/
│  ├─ __init__.py
│  ├─ config.py
│  ├─ sampling.py
│  ├─ parsing.py
│  ├─ quality.py
│  ├─ cst_runner.py
│  ├─ supervisor.py
│  ├─ windows_error_mode.py
│  └─ cli.py
├─ scripts/
│  └─ check_dataset_quality.py
├─ tests/
├─ run_dataset.py
├─ README.md
├─ DATASET_STRUCTURE.md
├─ pyproject.toml
└─ requirements.txt
```

`configs/dataset.yaml` 保存可提交的实验定义。`configs/dataset.local.yaml` 保存本机绝对路径并被 Git 忽略。

### 4.2 外部数据结构

```text
E:/数据集/cylinder-dataset/
├─ plans/
│  ├─ candidate_plan.csv
│  ├─ plan_metadata.json
│  └─ result_tree_schema.json
├─ raw/
│  ├─ A04_sobol_0000/
│  │  ├─ metadata.json
│  │  ├─ selected_h_tree_items.txt
│  │  ├─ selected_e_tree_items.txt
│  │  └─ fields/
│  │     ├─ H/H_001.txt ... H_031.txt
│  │     └─ E/E_001.txt ... E_031.txt
│  └─ ...
├─ .staging/
└─ logs/
   ├─ simulation_log.csv
   └─ supervisor_log.txt
```

`.staging` 只存放当前或中断尝试产生的临时频谱，不存放永久 CST 工程。成功样本通过 QA 后从 `.staging` 原子移动到 `raw`。

## 5. 配置设计与保护

### 5.1 本机配置

`configs/dataset.local.yaml` 使用以下本机路径：

```yaml
cst:
  template_path: E:/pycharm-code/cylinder-dataset/cylinder.cst
  python_api_path: D:/Program Files/CST Studio Suite 2026/AMD64/python_cst_libraries

dataset:
  root_dir: E:/数据集/cylinder-dataset
```

### 5.2 固定实验约束

配置验证必须拒绝以下偏离：

- 参数顺序不是 `[R, A, H, L, C, dc]`
- `A` 类别不是 `[4, 8, 12, 16]`
- seed 不是 `42/43/44/45`
- 每类候选数量不是 4096
- 每类主候选数量不是 3000
- 频率不是 0–200 MHz、2001 点
- H/E 探针数不是 31/31
- 必需结果分量不是 `Abs`
- 参数范围或派生公式改变

已有 `candidate_plan.csv` 默认不可覆盖。只有操作者显式使用 `--force-plan` 时才能重建计划。

配置加载后生成两个用途不同的哈希：

- `experiment_sha256`：只包含会改变科学数据定义的内容，包括模型哈希、参数顺序与范围、采样公式与 seed、频率轴、探针数、结果分量和输出语义。已有数据必须与该哈希一致。
- `runtime_config_sha256`：包含本机路径、超时、分块大小、暂停和重试设置，仅用于运行追踪。调整这些运行设置不改变数据集身份，但必须记入日志。

### 5.3 模型一致性

计划生成时记录 `cylinder.cst` 的 SHA-256。仿真前重新计算模板 SHA-256；若与计划不一致，程序停止，避免不同模板产生的样本混入同一数据集。

每个有效样本同时保存模板哈希、`experiment_sha256` 和 `runtime_config_sha256`。

## 6. 候选计划

### 6.1 Sobol 分组

每个 `A` 类别独立生成 5 维 Scrambled Sobol 序列：

| A | Seed | 候选数 | 主候选 | 补样候选 |
|---:|---:|---:|---:|---:|
| 4 | 42 | 4096 | 3000 | 1096 |
| 8 | 43 | 4096 | 3000 | 1096 |
| 12 | 44 | 4096 | 3000 | 1096 |
| 16 | 45 | 4096 | 3000 | 1096 |

使用 `scipy.stats.qmc.Sobol(d=5, scramble=True, seed=seed).random_base2(m=12)` 一次生成每类 4096 个点。

Sobol 维度顺序固定为：

```python
["u_R", "u_rho", "u_L", "u_C", "u_dc"]
```

### 6.2 参数转换

```text
R = 50 + 150 × u_R

rho_min = max(1.5, 80 / R)
rho_max = min(4.0, 500 / R)
rho = rho_min + u_rho × (rho_max - rho_min)
H = R × rho

L = 20 + 30 × u_L

C = 10^[log10(5) + u_C × (log10(210) - log10(5))]

dc = 0.30 + 0.30 × u_dc
```

单位分别为 `R/H/L: mm`、`C: pF`、`rho/dc: 无量纲`。

`H` 禁止二次裁剪。生成计划时必须检查 `80 ≤ H ≤ 500`、`1.5 ≤ rho ≤ 4.0` 和 `rho_min ≤ rho_max`。

### 6.3 主候选与补样池

- Sobol index `0–2999`：主候选
- Sobol index `3000–4095`：同 `A` 补样候选

候选 ID 格式固定为：

```text
A04_sobol_0000
A08_sobol_3000
A12_sobol_4095
```

`candidate_plan.csv` 包含以下列并按 `A`、`sobol_index` 排序：

```text
candidate_id,A,sobol_seed,sobol_index,candidate_role,
u_R,u_rho,u_L,u_C,u_dc,R,rho,H,L,C,dc
```

`candidate_role` 仅允许 `main` 或 `reserve`。

为保证计划 SHA-256 可重复，CSV 使用 UTF-8、LF 换行、固定列顺序和足以往返恢复 IEEE-754 double 的统一浮点格式写出。`plan_metadata.json` 记录计划文件 SHA-256、`experiment_sha256`、生成时间、公式版本和 SciPy 版本；生成时间不参与计划文件本身的哈希。

### 6.4 补样规则

- 先执行所有主候选。
- 只有通过完整 QA 的样本计入该 `A` 类别的有效数量。
- 主候选达到样本重试上限后仍失败，按 Sobol index 顺序使用相同 `A` 的 reserve 候选。
- 禁止跨 `A` 补样。
- 每类达到 3000 个有效样本后停止该类别。
- 某类 reserve 耗尽仍不足 3000 时停止并明确报告缺口；不得改变范围、seed 或随机生成额外候选。

## 7. 单样本 CST 工作流

### 7.1 临时工程

每次尝试从只读模板复制新的临时工程。临时 CST 工程和 `cst.results` 缓存位于代码仓中被忽略的 `.runtime` 目录，不进入 `raw` 数据集。

无论成功、样本失败还是基础设施失败，均尝试关闭工程、关闭当前 Design Environment，并清理本次临时工程和结果缓存。

永久样本目录中不保存 `.cst` 文件。

### 7.2 参数写入

严格按以下顺序调用 CST 参数写入：

| 顺序 | 数据参数 | CST 参数 | 数据单位 | 写入换算 |
|---:|---|---|---|---|
| 1 | R | R | mm | ×1 |
| 2 | A | A | count | ×1，且必须为 4/8/12/16 |
| 3 | H | H | mm | ×1 |
| 4 | L | L | mm | ×1 |
| 5 | C | C | pF | ×1e-12，写入 F |
| 6 | dc | dc | dimensionless | ×1 |

### 7.3 频率与求解

求解前在临时工程中设置：

```text
Frequency unit: MHz
Frequency range: 0, 200
Number of result data samples: 2001
Result data sampling mode: Frequency (linear)
```

目标频率 63.8 MHz 位于频率轴零基索引 638。运行频域四面体求解器后，更新 `1D Results/Probes` 的插值设置。

### 7.4 结果树选择

通过 `cst.results` 枚举 `0D/1D` 结果树。H 和 E 分别按以下条件筛选：

- 路径包含 `Probes`
- 路径包含 `H-Field` 或 `E-Field`
- 路径明确包含 `(Abs)`
- 排除 `X/Y/Z/Re/Im/Real/Imaginary`
- 自然编号排序
- 每类结果必须恰好为 31 项

第一个有效样本的 H/E 结果树名称和顺序写入 `plans/result_tree_schema.json`。后续样本必须完全一致，否则判为失败。

### 7.5 频谱导出

输出文件为两列文本：频率 MHz 与原始 `Abs` 数值。不得执行 dB 转换、平滑、归一化或默认插值。

严格要求每个探针输出：

- 2001 个有限数值点
- 频率从 0 到 200 MHz
- 与 `np.linspace(0, 200, 2001)` 在配置容差内一致
- H/E 所有探针频率轴一致

若 CST 未提供所需频率轴，该样本失败并重试，不进行二次重采样。

单样本输出形状：

```text
H: 31 × 2001
E: 31 × 2001
总标量数: 124062
```

## 8. 元数据与事务式完成

### 8.1 暂存

样本先写入：

```text
E:/数据集/cylinder-dataset/.staging/<candidate_id>_<attempt>/
```

频谱导出和 QA 均通过后，写入 `metadata.json`，再将完整目录原子移动到 `raw/<candidate_id>/`。

已存在的有效 `raw/<candidate_id>` 不覆盖。若同名目录存在但模型哈希、实验哈希或参数与计划不一致，程序停止并要求人工检查。

### 8.2 成功元数据

`metadata.json` 至少保存：

- `schema_version`
- `candidate_id`
- `status=valid`
- `parameters_dataset`：按 `[R,A,H,L,C,dc]` 保存的计划值
- `parameters_cst`：实际写入 CST 的值
- `parameter_order`
- `parameter_units`
- `rho`
- `sobol_seed`
- `sobol_index`
- `candidate_role`
- `model_path`
- `model_sha256`
- `experiment_sha256`
- `runtime_config_sha256`
- `frequency`
- `export.result_component=Abs`
- `export.selected_tree_items.h/e`
- `output_shape`
- `qa`
- `started_at`
- `completed_at`
- 可读取到的 CST/模型版本

失败候选不写入 `raw`。其参数、尝试次数、错误分类和错误文本保存到 `logs/simulation_log.csv`。

## 9. 单样本 QA

样本只有全部通过以下检查才有效：

1. 参数与 `candidate_plan.csv` 一致。
2. 参数顺序、单位转换、seed 和 Sobol index 一致。
3. 31 个 H 文件与 31 个 E 文件全部存在且非空。
4. 每个文件含 2001 个频率点。
5. 所有频率轴一致且符合 0–200 MHz 网格。
6. 展平总维度为 124062。
7. 结果树条目数量、顺序和 `Abs` 语义正确。
8. 输出不包含 NaN 或 Inf。
9. H 和 E 均非全零，且各自标准差不为零。
10. 模型哈希与实验哈希一致。

不设置未经验证的场强上下限。异常极值只作为警告写入 QA 报告，不自动删除样本。

## 10. 长批次监督与恢复

### 10.1 进程结构

- 监督进程选择候选、统计有效数量、触发补样并管理子进程。
- 子进程默认在一个 CST 会话中处理 10 个候选，然后退出。
- 子进程不连接用户已打开的 CST 会话。
- 每累计 50 次实际 CST 求解尝试，包括失败重试，关闭 CST 并暂停 120 秒。
- 数据根目录使用单写入者运行锁；检测到另一个有效监督进程时拒绝启动第二个 `simulate`。锁记录 PID、启动时间、主机、`experiment_sha256` 和 `runtime_config_sha256`。陈旧锁只在确认对应进程不存在后清除。

### 10.2 重试

默认值：

- 单个子进程内每个候选最多 2 次尝试
- 同一轮监督运行中每个候选最多 4 次尝试
- 失败后等待 30 秒并使用新的 CST 会话和临时工程重试

样本相关错误达到 4 次后，该候选标记为 `rejected` 并使用同 `A` reserve 候选。`rejected` 状态跨程序重启保留，不会在恢复时静默清零；以后如需重新尝试，必须由操作者显式指定候选并在日志中记录重新开放原因。

### 10.3 错误分类

样本相关错误包括：

- 求解器明确失败
- 样本级几何或数值失败
- 结果树、频率轴、探针文件或 QA 失败

基础设施错误包括：

- CST license 不可用
- CST Python API 或 Design Environment 连接断开
- 模板无法打开
- 输出目录无权限
- 磁盘或文件系统错误

基础设施错误不消耗候选补样池。连续基础设施错误达到配置阈值时停止监督运行，保留当前位置并报告阻塞原因。

### 10.4 断点恢复

严格 QA 在样本提交到 `raw` 前执行一次，并把通过状态、文件清单、行数和非空文件大小写入 `metadata.json`。恢复扫描采用快速完成检查，不重复解析全部频谱：

- `metadata.json` 存在且 `status=valid`
- 候选参数、模型哈希和实验哈希一致
- 62 个预期文件全部存在、非空，且与元数据文件清单一致
- 结果树 schema 与冻结版本一致

显式 `inspect` 或 `scripts/check_dataset_quality.py` 执行完整严格 QA，包括重新读取所有频率和值。监督恢复不以日志最后一行为唯一依据。

- 快速检查通过且已有提交时严格 QA 记录的样本跳过。
- `.staging` 下的过期尝试只在确认其路径位于数据根目录的 `.staging` 后清理。
- 不删除或覆盖 `raw` 中已通过 QA 的样本。
- 日志丢失时仍可由计划和磁盘样本重建完成数量。

### 10.5 进程清理

- 看门狗超时时只终止当前监督子进程及其进程树。
- 默认不按进程名称全局终止所有 CST 进程。
- 全局 CST 残留进程清理必须由操作者显式启用。

## 11. CLI 行为

代码库提供以下稳定入口：

```powershell
python run_dataset.py preflight --config configs/dataset.local.yaml
python run_dataset.py plan --config configs/dataset.local.yaml
python run_dataset.py status --config configs/dataset.local.yaml
python run_dataset.py simulate --config configs/dataset.local.yaml
python run_dataset.py inspect --config configs/dataset.local.yaml --sample-dir <sample_path>
python run_dataset.py retry-rejected --config configs/dataset.local.yaml --candidate-id <candidate_id> --reason <reason>
```

行为约束：

- `preflight` 不启动 CST。
- `plan` 只生成并验证候选计划，不启动 CST。
- `status` 只读扫描计划、日志和样本。
- `simulate` 才允许启动 CST；默认从当前断点继续。
- `inspect` 对单个现有样本执行严格 QA，不启动 CST。
- `retry-rejected` 不启动 CST，只为一个明确候选追加带原因的 `reopened` 事件；下一次 `simulate` 才重新尝试该候选。
- 不提供一次命令自动生成计划并立即启动全部 12000 样本的隐式流程。

`status` 使用快速完成检查，不读取所有频谱数值；完整数据复检由 `check_dataset_quality.py` 明确触发。

## 12. 自动测试

自动测试不启动 CST，覆盖：

- 配置合并和固定实验约束
- 四个 Sobol seed 的确定性
- 4096/3000/1096 数量与候选 ID
- 条件 `rho`、`H` 派生及禁止裁剪
- `C` 的对数采样和 pF 到 F 转换
- 六个参数写入顺序
- 主候选与同 `A` reserve 选择
- reserve 耗尽行为
- 结果树 `Abs` 选择与分量排除
- 2001 点文本解析与频率轴严格检查
- 缺文件、NaN、Inf、全零和零方差
- 元数据与计划一致性
- 事务式完成、跳过和恢复
- 样本错误与基础设施错误分类
- 看门狗仅清理当前子进程树

## 13. 验收标准

代码实施阶段完成的验收条件：

1. 所有不启动 CST 的自动测试通过。
2. `preflight` 能检查本机配置、模板、API 路径和实验定义且不启动 CST。
3. 候选计划可重复生成，内容和 SHA-256 稳定。
4. 候选计划恰好为 16384 行，每类 4096 行。
5. dry-run 或 `status` 能正确显示每类主候选、reserve 和有效数量。
6. 从空数据目录和中断状态均可重建运行状态。
7. 源码、README 和配置中不包含自动开始完整 12000 样本批跑的行为。
8. 代码调试完成后，真实 CST 单样本试跑必须另行获得用户确认。

## 14. 版本控制与发布

- 当前阶段初始化本地 Git，仅记录设计和代码版本。
- 不配置 GitHub 远程仓库。
- 不执行 `git push`。
- 代码、自动测试和真实 CST 单样本调试完成后，再由用户决定是否同步 GitHub。

## 15. 风险与后续验证

- 当前模板没有已保存结果，真实结果树名称仍需通过首个 CST 样本验证；代码以动态枚举、严格 `Abs` 筛选和首样本冻结 schema 降低风险。
- CST COM/API、license 和求解时长只能在真实运行环境中验证，因此自动测试不能替代单样本 CST 试跑。
- 模板当前记录为 1001 个结果点，运行器必须在临时副本中覆盖为 2001 点并对实际导出轴进行严格确认。
- ASCII 频谱的总体磁盘占用可能达到数十 GB，具体取决于数值格式；`preflight` 和 `status` 必须报告可用空间，但不以未经实测的固定容量阈值阻止运行。
- 完整批跑前必须按 1、少量样本、分块批次逐步扩大；任何参数范围、seed、频率、探针或模型变化都需要新的实验定义和数据根目录。
