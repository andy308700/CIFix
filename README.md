# CIFix

CIFix 是一个面向 Python 行为回归的多 Agent 修复原型。它读取模拟工单和基准源码，由规划角色分诊、验证角色设计用例、修改角色生成 Git 补丁。Docker 执行修复前后的测试，协调器根据结果决定验收、返工或转人工。启用 MySQL 后，可按运行 ID 查询任务和交接记录。

**技术栈**　Python · LangGraph · DeepSeek API · Git · Docker · pytest · MySQL

## 看一次完整演示

折扣函数把显式传入的 `0` 当成未传，导致原价 100 元的订单被算成 90 元。规划角色确认进入修复，验证角色先登记验收用例，修改角色生成补丁，区分 `None` 和 `0`。在独立演示仓库中，原有 CI 从 **3/3** 降到 **2/3**；应用真实模型补丁后，Docker 验收和独立保留测试各通过 **6/6**，随后创建了本地 Git 修复提交。

- [失败测试报告](eval/evidence/git-flow-demo-20261203-191807/evidence/02-bug-ci/result.json)
- [真实模型生成的补丁](eval/evidence/git-flow-demo-20261203-191807/candidate.diff)
- [修复后 Docker 验收](eval/evidence/git-flow-demo-20261203-191807/evidence/04-candidate-acceptance/result.json) · [保留测试](eval/evidence/git-flow-demo-20261203-191807/evidence/05-candidate-holdout/result.json)
- [本地 Git 提交记录](eval/evidence/git-flow-demo-20261203-191807/evidence/git-log.txt) · [端到端结果](eval/evidence/git-flow-demo-20261203-191807/result.json)

演示提交由独立 Git 演示仓库中的验收流程创建。CIFix 的日常入口把补丁和验收报告交给开发者审查。

## 工程验收案例

除了折扣场景，还可以重放三类订单故障。它们使用预写的补丁和验收用例，实际执行 Git 补丁应用与 pytest。结果用于验证工程流程，单独于 DeepSeek 对照评测统计。

| 案例 | 修复前应看到的结果 | 修复后的验收条件 |
| --- | --- | --- |
| `invoice-syntax` | 发票函数定义缺少冒号，编译报 `SyntaxError`，两项行为测试跳过 | 编译通过，含运费与免运费的金额均正确 |
| `shipping-threshold` | 满 50 元仍被收取运费，低于和高于门槛的用例通过 | 低于 50 元收费，等于和高于 50 元免运费 |
| `empty-basket` | 计算空购物篮均价时报 `ZeroDivisionError`，非空用例通过 | 空篮返回 0，单件金额和均价取整行为保持正确 |

```powershell
$run = "runs/engineering-$(Get-Date -Format yyyyMMdd-HHmmss)"
foreach ($case in 'invoice-syntax', 'shipping-threshold', 'empty-basket') {
    python -B -m ci_agent run --case $case --output "$run/$case"
}
python -B -m ci_agent inspect --output "$run/invoice-syntax"
```

每个案例的 `baseline/result.json` 记录故障复现，`attempts/01/patch.diff` 记录源码改动，`attempts/01/verification.json` 记录修复后结果。语法案例要求在修复后实际执行先前跳过的两项测试。也可以在 `run` 命令中加入 `--docker-image cifix-pytest:local`，用 Docker 执行同一套验收。

## 快速复现

需要 Python 3.13 和 Git。在项目目录运行以下命令，使用脚本化角色重放一次修复和返工。这条路径无需模型密钥。

```powershell
python -m pip install -r requirements.txt
python -B -m ci_agent run --case coordination --output runs/demo-local
python -B -m ci_agent inspect --output runs/demo-local
```

要用 Docker 执行验收，先启动 Docker 的 Linux 引擎，再构建镜像。在 `run` 命令加上 `--docker-image cifix-pytest:local`，并指定新的输出目录。

```powershell
docker build --file Dockerfile.pytest --tag cifix-pytest:local cases/discount_regression
```

要用真实模型生成补丁，把 `.env.deepseek.example` 复制为 `.env.deepseek`，填写自己的 `DEEPSEEK_API_KEY`。下面的评测会执行真实模型调用、Docker 验收和独立保留测试。

```powershell
python -B -m ci_agent eval --cases discount --modes three --docker-image cifix-pytest:local --output runs/cloud-smoke
```

如果要留存数据库轨迹，把 `.env.mysql.example` 复制为 `.env.mysql`，为应用账户和 root 分别设置本地密码。启动专用 MySQL 容器后，在运行命令中加 `--mysql`，再用输出里的运行 ID 查询任务和事件。

```powershell
docker compose --env-file .env.mysql --file compose.mysql.yaml up -d --wait mysql
python -B -m ci_agent inspect --run-id <RUN_ID>
```

## 协作与评测

- 验证角色的用例先在基准版本上验证。目标用例必须复现问题，保护用例必须通过。设计不合格时可修订一次。候选补丁的行为检查失败时，修改角色另有一次返工机会。
- MySQL 对运行状态、任务和消息做事务更新。重复提交只更新一次，旧计划的迟到结果会被拒收。测试日志、补丁和事件副本按运行归档。
- 对照评测包含 **12 个模拟案例 × 3 种模式**和 **6 次协调专项**。固定三 Agent 在历史基线修复 **6/8** 个修复案例，另有 **4/4** 个无需修复的案例处置正确。验收用例预检改进后，`explicit-rate` 通过同模式定向复测。`coordination-rounding` 曾在动态协调＋并行专项中通过，仍需在选定的发布模式下与其余案例完整复测。[完整报告与逐题记录](eval/results-2026-12-03.md)

重跑主评测和协调专项时，为每次运行指定新的输出目录。结果保存在各自的 `summary.json` 中。

```powershell
python -B -m ci_agent eval --modes single two three --docker-image cifix-pytest:local --output runs/benchmark
python -B -m ci_agent eval --cases coordination coordination-rounding --modes three dynamic full --docker-image cifix-pytest:local --output runs/coordination-benchmark
```

## 发布验收

工程验收要求项目测试套件通过，包括语法、业务边界、运行时异常，以及基准未复现时拒绝进入修复。发布效果验收使用带动态协调的三角色模式，在同一次完整云端评测中检查以下条件。

- 8 道修复题全部通过普通验收和独立保留测试。
- 4 道无需修复的题全部正确处置，且没有产出补丁。
- 已评分候选没有新增回归。缺题、重复或混入其他样例时，判定评测证据不完整。

动态模式记录模型分诊建议，由协调器根据模拟工单中的故障证据校验路线。进入修复后，验证角色给出测试输入，程序依据已确认的折扣规则计算预期值，再用旧版本确认这些输入是否区分故障与正常行为。用例仍无法通过预检时，如果目标用例已经复现故障，可改用旧版本已通过的参考用例作为保护用例，并再次执行预检。涉及历史规则的样例会先补充规则，再验收候选补丁。

```powershell
python -B -m pytest -q tests
$run = "runs/release-$(Get-Date -Format yyyyMMdd-HHmmss)"
python -B -m ci_agent eval --modes dynamic --docker-image cifix-pytest:local --output $run
python -B -m ci_agent accept --summary "$run/summary.json" --mode dynamic
```

`evaluation_finished` 表示评测跑完。最后一条命令输出 `acceptance_passed` 才表示该轮通过发布效果验收，失败时会列出对应案例并以非零状态退出。有历史规则可查的案例应先补充证据，找不到规则时应转人工。定向复测用于确认单项修复，完整评测用于发布验收。

2026 年 12 月 15 日，更新后的动态三角色模式完成一次完整 DeepSeek 与 Docker 验收，修复题 **8/8**、非修复题处置 **4/4**，独立保留测试未发现新增回归。本轮结果适用于这批受控案例。[逐题评测记录](eval/evidence/release-2026-12-15/summary.json)
