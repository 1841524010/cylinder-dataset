# Cylinder 超材料线圈 CST 数据集运行仓库

本仓库负责候选计划生成、CST 批量仿真、原始探针频谱导出、逐样本参数记录、严格质量检查和可恢复运行。数据划分、归一化、模型训练和逆向设计在数据集完成后另行建设。

## 冻结的数据定义

- 输入顺序：`[R, A, H, L, C, dc]`。
- 采样器：`qmc.Sobol(d=6, scramble=True, seed=42).random_base2(m=14)`。
- Sobol 维度顺序：`[u_R, u_A, u_rho, u_L, u_C, u_dc]`。
- 候选池：16384 个；index `0–11999` 为 main，`12000–16383` 为 reserve。
- 样本编号：`sample_000001–sample_016384`。
- `A_choices=[4,8,12,16]`，`A=A_choices[floor(4*u_A)]`。
- 完成条件：全局严格有效样本数达到 12000；A 分布只用于监控和报告。
- `R=50–200 mm`；条件采样 `rho=H/R`，`H=80–500 mm`，不裁剪。
- `L=20–50 mm`；`C=5–210 pF` 对数均匀；`dc=0.30–0.60`。
- 写入 CST 时仅 `C` 从 pF 乘 `1e-12` 转为 F。
- 频率：`0–200 MHz`、2001 点、步长 `0.1 MHz`；目标频率 `63.8 MHz`。
- 输出：31 路 H-field `(Abs)` 与 31 路 E-field `(Abs)`，不插值、不平滑、不转 dB。
- 不永久保存样本 CST 工程，只保存计划、参数、metadata、结果树清单和 62 路频谱。

完整科学定义见根目录 `cylinder数据集构建指南.docx`，代码设计见 [联合6维设计规格](docs/superpowers/specs/2026-07-14-cylinder-6d-sobol-controller-design.md)。

## 路径与本机配置

代码仓库：`E:\CODE\cylinder-dataset`

数据根目录：`E:\数据集\cylinder-dataset`

本机路径位于 Git 忽略的 `configs/dataset.local.yaml`。科学定义位于 `configs/dataset.yaml`；代码会拒绝参数顺序、采样维度、seed、范围、频率或输出定义的静默变化。

```powershell
python -m pip install -r requirements.txt
```

若 `python` 未加入 PATH，可在当前终端设置：

```powershell
$env:CYLINDER_PYTHON = "C:\ProgramData\anaconda3\python.exe"
```

## 一键总控

在 PyCharm 中打开根目录 `run_dataset.py`，直接点击“运行”；命令行等价方式为：

```powershell
python run_dataset.py
```

总控执行顺序为：

```text
只读预检
→ 创建或校验冻结的16384行候选计划
→ 清理允许列表内的遗留用户级CST进程
→ 从计划第1行执行blocked scan与runnable scan
→ 首样本严格QA门禁
→ 按全局index运行main及必要的reserve候选
→ 全局有效数达到12000后安全停止
```

启动和断点恢复终端采用 Supervisor 扫描记录；每检查100行输出一次里程碑，不逐样本刷屏。已有7个严格有效样本时示例如下：

```text
Cylinder CST dataset builder
Config : E:\CODE\cylinder-dataset\configs\dataset.local.yaml
Output : E:\数据集\cylinder-dataset
Plan   : reuse E:\数据集\cylinder-dataset\plans\candidate_plan.csv
Supervisor: rows=1-16384, target_valid=12000, chunk_size=5, pause_every=50, pause_seconds=120s, resource_retry=60s, resource_failure_limit=10
Supervisor: 2026-07-15 16:00:00 | cleanup CST processes after start
Supervisor: 2026-07-15 16:00:01 | cycle=1 scan from row=1
Supervisor: 2026-07-15 16:00:02 | blocked scan completed through row=8
Supervisor: 2026-07-15 16:00:02 | scan completed through row=8
Supervisor: 2026-07-15 16:00:02 | cycle=1, launch sample_000008, start=7, limit=5
[    7/12000 ............................   0.1%     0.0s] sample_000008 | prepare output folder
[    7/12000 ............................   0.1%    19.2s] sample_000008 | solve CST
```

详细参数、哈希、事件、重试和错误信息保存在数据目录的 `plans`、样本 `metadata.json` 和 `logs` 中。

## 中断、重试与续跑

- `Ctrl+C` 会终止本次总控所属的子 Python、CST Design Environment 和 Solver 进程树。
- PyCharm 强制停止时，Windows Job Object 负责清理所属子进程树。
- 中断尝试和基础设施故障不消耗样本的 5 次重试额度。
- CST 资源耗尽时关闭当前子进程树，等待 60 秒，从 row 1 重新扫描后自动续跑。
- 一个子批次成功后连续资源耗尽计数清零；连续发生 10 次时明确停止。
- 样本求解、导出或 QA 问题累计 5 次后标记为 rejected。
- 再次运行 `run_dataset.py` 会从 row 1 校验计划和正式样本，定位到首个可运行候选后自动续跑。
- main 不足部分按全局 index 使用 reserve；候选池耗尽仍不足 12000 时明确停止并报告缺口。

## 严格有效样本

样本只有同时满足以下条件才会原子发布到 `raw/sample_xxxxxx/`：

- CST 求解正常结束；
- 正好选择 31 路 H-field 和 31 路 E-field 的 `(Abs)` 结果；
- 62 个频谱文件存在、非空、可解析；
- 每路频率轴为 `0–200 MHz`、2001 点、步长 `0.1 MHz`，且 H/E 频率轴一致；
- 输出维度为 `2×31×2001=124062`；
- 无 NaN、Inf、全零或整块零标准差；
- 结果树与首个严格有效样本冻结的 schema 一致；
- metadata 的编号、六维坐标、参数、模型哈希、实验哈希与计划一致。

## 分阶段检查命令

只读预检：

```powershell
.\scripts\run_dataset.ps1 preflight
```

创建一次候选计划：

```powershell
.\scripts\run_dataset.ps1 plan
```

查看下一批但不启动 CST：

```powershell
.\scripts\run_dataset.ps1 simulate --dry-run --limit 1
```

首样本试跑：

```powershell
.\scripts\run_dataset.ps1 simulate --limit 1
.\scripts\run_dataset.ps1 inspect --candidate-id sample_000001
```

查看状态或恢复批跑：

```powershell
.\scripts\run_dataset.ps1 status
.\scripts\run_dataset.ps1 simulate
```

人工复核后重开 rejected 候选：

```powershell
.\scripts\run_dataset.ps1 retry-rejected --candidate-id sample_000123 --reason "已确认许可证故障，不是样本故障"
```

## 旧数据保护

v1 的按 A 分组计划、`A04_sobol_0000` 类目录、旧结果树 schema 和旧日志与联合6维计划不兼容。预检会明确阻断，不会覆盖、删除或混用这些科研产物。旧数据迁移必须先审计并获得明确授权。

## 验证代码库

以下测试不启动 CST：

```powershell
python -m pip install -r requirements-dev.txt
.\scripts\run_tests.ps1
```

测试覆盖配置冻结、6维采样确定性、参数映射、全局调度、reserve 补样、频谱 QA、metadata 追溯、状态恢复、进度格式和 Windows 子进程树清理。

## 安全边界

- 不连接用户已打开的 CST 环境；受监督子进程建立独立 Design Environment。
- 不修改原始 `cylinder.cst`；每次尝试只操作 `.runtime` 下的临时副本。
- 严格 QA 通过后才将 staging 目录原子发布到 raw。
- 计划、raw、schema 或日志不兼容时停止，不自动覆盖。
- 启动时只按冻结允许列表清理用户级 Design Environment 与 Solver 进程；不终止 CST 分布式计算服务或 FlexNet 许可证进程。
- 运行期间由 Windows Job Object 终止本次总控创建的 Python/CST 子进程树。
