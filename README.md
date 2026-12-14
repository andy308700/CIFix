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
- 对照评测包含 **12 个模拟案例 × 3 种模式**和 **6 次协调专项**。历史基线中，单、双、三 Agent 分别修复 **6/8、7/8、6/8** 个修复案例。后续改进了验收用例预检和取整覆盖，原失败的两题已经复测通过。这些结果来自一个受控 Python 样例仓库。协调专项通过脚本注入事件，模型负责后续的用例设计和修改。[完整报告与逐题记录](eval/results-2026-12-03.md)

重跑主评测和协调专项时，为每次运行指定新的输出目录。结果保存在各自的 `summary.json` 中。

```powershell
python -B -m ci_agent eval --modes single two three --docker-image cifix-pytest:local --output runs/benchmark
python -B -m ci_agent eval --cases coordination coordination-rounding --modes three dynamic full --docker-image cifix-pytest:local --output runs/coordination-benchmark
```
