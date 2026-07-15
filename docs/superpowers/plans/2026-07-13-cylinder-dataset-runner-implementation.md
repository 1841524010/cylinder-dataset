# Cylinder 数据集运行代码库实施计划

> 历史文档：本计划已由 `2026-07-14-cylinder-6d-sobol-implementation.md` 取代，仅保留用于变更追溯，不作为当前实现或运行依据。

依据：`docs/superpowers/specs/2026-07-13-cylinder-dataset-runner-design.md`

## 阶段 1：项目与配置骨架

- 建立 `src` 包、CLI、配置模板、本机配置、`.gitignore`、依赖声明。
- 配置层区分 `experiment_sha256` 与 `runtime_config_sha256`。
- 预检不启动 CST，不创建或改写采样计划。

验证：配置单元测试覆盖固定参数顺序、频率、探针、seed、路径解析和哈希稳定性。

## 阶段 2：候选计划

- 使用四组独立 Scrambled Sobol `random_base2(m=12)`。
- 实现 `R/rho/H/L/C/dc` 变换和无裁剪断言。
- 写出规范化 `candidate_plan.csv` 与 `plan_metadata.json`。
- 默认拒绝覆盖已有计划。

验证：计划恰好 16384 行，每类 4096 行，主候选 3000、reserve 1096，重复生成 SHA-256 一致。

## 阶段 3：解析与 QA

- 严格解析 CST 两列频谱。
- 校验 62 个文件、2001 点、统一频率轴、有限值、非全零和非零方差。
- 严格选择 31H/31E 的 `(Abs)` 结果树并冻结顺序。
- 提供提交时严格 QA 与恢复时快速完成检查。

验证：使用合成探针文件覆盖成功、缺文件、错频率、NaN/Inf、全零和结果树分量错误。

## 阶段 4：CST 单样本运行器

- 每次尝试复制独立临时工程。
- 按 `[R,A,H,L,C,dc]` 写入，`C` 转换为 F。
- 临时设置 0–200 MHz、2001 点线性结果采样。
- 使用 `cst.results` 导出 `Abs` 频谱，不做二次插值。
- 严格 QA 后写 metadata 并原子发布，不保存永久 `.cst`。

验证：通过 fake CST/result 对象测试参数顺序、结果树筛选、元数据和事务发布；不启动真实 CST。

## 阶段 5：监督与恢复

- 单写入者运行锁。
- 子进程分块、看门狗、仅终止当前子进程树。
- 每候选 2 次子进程内尝试、4 次持久上限。
- 区分样本错误与基础设施错误。
- rejected 持久化、显式 reopen、同 `A` reserve、reserve 耗尽报告。
- 每 50 次求解尝试暂停 120 秒。

验证：纯 Python 测试覆盖候选选择、跨重启状态、同类补样、锁和错误分类。

## 阶段 6：文档与验收

- README、DATASET_STRUCTURE、质量检查脚本和复制即用命令。
- 运行全部不启动 CST 的测试。
- 运行 `preflight` 的安全子集和计划 dry-run；不写入 `E:/数据集/cylinder-dataset`。
- 不执行真实仿真，不配置远程，不推送 GitHub。
