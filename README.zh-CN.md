# rsi-lean

[English](README.md)

一个离线实验框架，用 Python 编写，只依赖标准库。按机械动作说，它做以下几件事：

- 冻结运行清单（manifest）：输入摘要、环境指纹、随机种子、预算、动作菜单和规则摘要。本仓库不使用语言模型，所以没有采样参数。
- 写只追加的 JSONL 日志，事件有稳定 ID，并做去重。
- 在确定性假时钟（fake clock）下，让四个选择臂（A0–A3）处理 34 道小型 Lean 4 夹具题。
- 模拟器产生的每个证明产物都交给独立核验器检查。
- 离线重放日志，并检查十二条不变量。
- 跨臂写出配对汇总。

各臂只在一个因素上不同：

| 臂 | 改变的内容 |
|---|---|
| A0 | 题与题之间重置状态 |
| A1 | 固定规则，读取同样的可见历史和实时预算（距该题宽限截止点的剩余时间） |
| A2 | 在固定动作菜单上在线更新 |
| A3 | A2 的选择器，另加宏；宏只有经独立核验后才准入 |

## 状态：阶段 `fixture_fake_clock`

- 所有结果都来自假时钟模拟器和夹具真值。无论出现在哪里，都标为模拟：
  - 证据标签为 `sim_attempt`、`sim_check`、`sim_recheck`；
  - 证书带 `"simulated": true`；
  - 每份汇总的第一行是 `SIMULATED` 横幅。
- 固定版本 Lean 核验器（`rsi/verifier.py` 中的 `LeanVerifier`）已经写好，但未经验证：阶段 `fixture_fake_clock` 不使用 Lean 工具链，因此不运行任何 Lean 进程。它的纯函数部分有单元测试：预检查（固定菜单绑定和词法过滤）、检查文件文本、命令参数、消息解析、进程限制取值和磁盘环境检查。

已知缺口（完整列表见 [docs/architecture.md](docs/architecture.md) 第 13、14 节）：

- 本阶段没有任何保留集题族是迁移探针。没有保留集题能使用宏，所以按构造，主对比 A3 - A2 在保留集上没有可以记录的宏使用。在每份汇总中，它在保留集上都是 24 对，增益 0、损失 0（两臂都按时的平局 8，两臂都未按时的平局 16）（模拟）。替代项提议器，即确定性绑定器 `theorem.resolve_binding`，只覆盖训练集和开发集的命题形状，而基础动作菜单中也没有只被保留集参考证明使用的步骤。三个保留集题族各自属于以下两种角色之一（见 [fixtures/README.md](fixtures/README.md)）：
  - `fam_ho_det` 是对照题族。它只能通过训练参考路径也在用的一个通用基础动作关闭：`ring_close`（`tr_ring` 的参考动作）。
  - `fam_ho_norm` 和 `fam_ho_orbit` 是不变量题族，它们的参考路径任何臂都无法复现（`binder_cannot_resolve`）。
- `fam_ho_norm` 和 `fam_ho_det` 只根据结构确定，确定时还没有用它们做过任何模拟运行。四个原保留集题族在数学实质上是某个训练或开发题族的变体，因此以新 ID 与同源变体列在一起：`ho_cube_01..02` 现为 `diag_sq_cube_01..02`（`ZMod 9` 和 `ZMod 7` 中的立方：把 `dev_sq` 的剩余表换了指数；`diag_sq_cube_02` 同时也是因式分解后的 `tr_frob_02`，见下一条），`ho_frob_01..02` 现为 `diag_frob_units_01..02`（单位群形式的费马小定理；`tr_frob` 把它写成 `x ^ p = x`），`ho_ring_01` 现为 `diag_ring_diffsq_01`（平方差，与 `tr_ring` 的恒等式一样是特殊乘积恒等式），`ho_consec_01..02` 现为 `diag_frob_consec_01..02`。令 y = x + 1，命题 `∀ x : ZMod 6, x * (x + 1) * (x + 2) = 0` 说的就是 y ^ 3 = y，即对 3 和对 2 的费马小定理合在一起，而这正是 `tr_frob` 的来源；命题 `∀ x : ZMod 24, x * (x + 1) * (x + 2) * (x + 3) = 0` 说的是 `ZMod 24` 的每个单位的平方都是 1，即单位群形式的对 3 的费马小定理与 `dev_sq_02` 的表中奇数行合在一起。这两次调整都只根据命题本身决定，而不是根据结果。手工维护的登记表 `fixtures/expected/same_source_registry.json` 使得：只要某个保留集命题在污染检查的四种比较（普通、带符号常数、规范化、数字记为原子）中的任何一种下与登记过的同源命题相同，污染检查就会失败；因此要把这些题目移回保留集，必须有意删除对应的登记条目。
- 有些题族在数学上的关系是它们的标签看不出来的。[fixtures/README.md](fixtures/README.md)（「Relations between families」一节）逐条记录了这些关系及其理由：`dev_walk`、`tr_piles` 和 `tr_affine` 基于同一个理由，所以 A3 的宏满足「两个不同来源」和「通过开发集准入」这两个条件只是就标签而言；`ho_norm` 依赖 `ho_det_01` 的行列式恒等式，而按源题组的自助法把它们的源题组当作两个独立的簇，并且它的不变性是 `dev_walk`、`tr_piles` 和 `tr_affine` 共有的那个理由的乘法类比；`ho_orbit` 守恒的是 `tr_piles` 的那个量；两道原 `ho_consec` 题重述的是 `tr_frob` 的数学内容，这就是两者都被移出保留集的原因；`diag_sq_cube_02` 也是因式分解后的 `tr_frob_02`，因为 x (x ^ 3 - 1) (x ^ 3 + 1) = x ^ 7 - x，而 `ZMod 7` 是域。本阶段的代码不依据前三条关系做任何处理，所以没有任何报告的数字反映它们。依据它们处理会改变数字：把 `tr_affine` 和 `tr_piles` 的父轨迹算作同一个来源，A3 的多步宏的父轨迹就达不到 `min_sources = 2`，A3 因而不准入任何宏；把 `ho_norm` 和 `ho_det` 的源题组合并，保留集上就只剩 2 个源题组簇，保留集上 A1 - A0 的按源题组区间也会变窄；无论哪种处理，主对比的区间都保持为 [0, 0]（模拟）。
- 结构性污染检查只比较命题的形状，因此发现不了在实质上改写过的命题，例如因式分解后的形式或换元后的形式；已知的情形由标签和同源登记表记录。
- `fixtures/expected/contrast_fixtures.json` 中的对比夹具记录了一个缺口。预先声明的成本设置中，没有一个能让每个对比都同时得到一个正例和一个负例训练题，所以保留了基线成本常数；在这组常数下，A2-A1 和 A3-A2 没有正例。
- Lean 夹具未经检查：阶段 `fixture_fake_clock` 不使用 Lean 工具链，本仓库也不包含任何 Lean 结果。`fixtures/` 下的每个 Lean 文件（包括 lakefile）都未编译，并标为 `lean_status: unchecked`；在可选的 CI Lean 作业通过之前，这些文件和 `LeanVerifier` 路径都未经检查。该作业只在手动触发工作流时运行。它只会发送某个臂能复现的参考产物以及 `native_decide` 陷阱，并把其余题目列在 `not_sent` 下。
- 可选的 CI Lean 作业的安装程序哈希 `ELAN_INIT_SHA256` 为空，所以该作业会在安装步骤失败，即失败即关闭（fail closed）。它固定的 elan、Lean 工具链和 Mathlib 版本都未经核实。
- 本仓库不包含任何 CI 结果。在 `.github/workflows/tests.yml` 中的工作流于 Linux 和 macOS 上通过之前，它的紧预算配置步骤和 POSIX 代码路径（`LeanVerifier` 的 rlimit 路径，其测试在 Windows 上跳过）在这些系统上未经验证。

## 环境要求

Python 3.10 或更高版本。无需安装任何东西，本软件包也不会下载任何东西；可选的 CI Lean 作业会下载固定版本的工具链和 Mathlib 缓存。所有命令都在仓库根目录运行。

本地测试使用 CPython 3.12。CI 矩阵加入了 3.10 以及 macOS、Linux、Windows；在它通过之前哪些内容未经验证，见上面的「状态」。

`-X utf8` 让各平台的文件读写都用 UTF-8。`-B` 避免在仓库中生成 `__pycache__`。

## 快速开始

下表的运行时间是在一台机器上用 CPython 3.12 测得的单次近似墙钟时间。

| # | 命令 | 时间 | 作用 |
|---|---|---|---|
| 1 | `python -X utf8 -B -m unittest discover -s tests -t .` | 85 秒 | 430 个测试，输出 `OK (skipped=3)`。跳过的是实时 Lean 测试（它需要本地固定版本的工具链）、一个平台相关的进程限制测试（Windows 上跳过 POSIX rlimit 测试，其他平台跳过 Windows 作业对象测试），以及可选的拒用词表检查（只有设置了 `RSI_LEAN_DENY_FILE` 才运行，见「安全」）。 |
| 2 | `python -X utf8 -B -m rsi run-arm --config configs/stage1.json --arm all --seed-set fixed --repeat 2` | 10 秒 | 8 次运行：A0–A3 各重复两次，每次约 1 秒。对每个臂比较第 0 次与第 1 次重复的记录哈希。 |
| 3 | `python -X utf8 -B -m rsi run-arm --config configs/stage1.json --arm all --seed-set alt --repeat 2` | 10 秒 | 同上，换用第二套种子。 |
| 4 | `python -X utf8 -B -m rsi replay runs/A3-fixed-77365ff40b4f-r0` | 0.6 秒 | 从日志重建这次运行，检查不变量 I1–I12，并重算哈希。 |
| 5 | `python -X utf8 -B -m rsi validate-manifest runs/A3-fixed-77365ff40b4f-r0/manifest.json` | 0.2 秒 | 根据磁盘上的文件重算清单中的每个摘要。 |
| 6 | `python -X utf8 -B -m rsi summarize runs/A0-fixed-77365ff40b4f-r0 runs/A1-fixed-77365ff40b4f-r0 runs/A2-fixed-77365ff40b4f-r0 runs/A3-fixed-77365ff40b4f-r0 --out runs/summary-fixed` | 0.6 秒 | 写出 `summary.json` 和 `summary.md`。 |
| 7 | `python -X utf8 -B -m rsi summarize runs/A0-alt-77365ff40b4f-r0 runs/A1-alt-77365ff40b4f-r0 runs/A2-alt-77365ff40b4f-r0 runs/A3-alt-77365ff40b4f-r0 --out runs/summary-alt` | 0.6 秒 | 同上，针对种子集 `alt` 的运行。 |
| 8 | `python -X utf8 -B -m rsi verify --task tr_ring_01 --artifact examples/artifacts/accept_tr_ring_01.json` | 0.2 秒 | 用阶段 1 核验器检查一个产物。退出码 0（接受）。 |
| 9 | `python -X utf8 -B -m rsi verify --task tr_frob_01 --artifact examples/artifacts/t12b_native_decide_tr_frob_01.json` | 0.2 秒 | 退出码 1：拒绝，理由 `forbidden_axiom`。 |
| 10 | `python -X utf8 -B -m rsi verify --task tr_ring_01 --artifact examples/artifacts/accept_tr_ring_01.json --verifier lean` | 0.2 秒 | 退出码 3：`toolchain_missing`。不会启动任何进程。 |
| 11 | `python -X utf8 -B -m rsi run-arm --config configs/stage1.json --arm A3 --repeat 2 --runs-root runs/crash-demo --crash-after validation_finished:3` | 3 秒 | 第 0 次重复在第三个 `validation_finished` 事件后崩溃，随后恢复，再与第 1 次重复比较。恢复后的运行的 `host.json` 状态为 `resumed`。 |
| 12 | `python -X utf8 -B -m rsi run-arm --config configs/stage1_tight.json --arm all --seed-set fixed --repeat 2 --runs-root runs/tight` | 10 秒 | 紧预算配置（见下面的说明）：8 次运行，按第 2 行的方式比较各次重复。 |
| 13 | `python -X utf8 -B -m rsi summarize runs/tight/A0-fixed-de58d2278d4f-r0 runs/tight/A1-fixed-de58d2278d4f-r0 runs/tight/A2-fixed-de58d2278d4f-r0 runs/tight/A3-fixed-de58d2278d4f-r0 --out runs/summary-tight` | 0.6 秒 | 写出紧预算运行的汇总。 |

关于这些命令：

- 运行目录名为 `<arm>-<seed set>-<config digest>-r<repeat>`（臂、种子集、配置摘要、重复序号）。`77365ff40b4f` 是 `configs/stage1.json` 的摘要，`de58d2278d4f` 是 `configs/stage1_tight.json` 的摘要。文件解析后的内容改动时，对应摘要会变。`run-arm` 会打印准确的目录名。
- `configs/stage1_tight.json` 是 `configs/stage1.json` 改了两处预算的版本：迟到宽限从 200 毫秒改为 10 毫秒；另加一条取消策略，在到达后 91 毫秒触发，即宽限截止点（80 毫秒截止期加 10 毫秒宽限）之后 1 毫秒。到宽限截止点仍在运行的尝试以 `timed_out` 结束，到 91 毫秒仍在等待核验结论的尝试以 `cancelled` 结束，所以两种结果都会在真实夹具上出现。A1–A3 在到达时看到的实时预算是 90 毫秒，而不是 280 毫秒。在固定种子的运行中，`cancelled` 只出现在 `diag_same_source` 题上。
- 运行输出写入 `runs/`，git 忽略这个目录。上面的命令可以重新生成它，所以不经 git 复制这个文件夹时请把它排除在外（`git archive` 会排除它）。
- `examples/artifacts/` 中的其余示例产物给出下列拒绝，退出码都是 1：
  - `wrong_goal_tr_affine_01.json`：`wrong_goal`；
  - `missing_proof_tr_ring_01.json`：`missing_proof`；
  - `env_changed_tr_affine_01.json`：`env_mismatch`。

  按文件名使用 `--task tr_affine_01` 或 `--task tr_ring_01`。
- 重新生成示例产物：`python -X utf8 -B examples/make_artifacts.py`。重新生成夹具：`python -X utf8 -B fixtures/_gen/generate.py --out fixtures`。两者都与已提交文件逐字节一致。

## 五个入口（`python -m rsi`）

| 命令 | 参数 | 退出码 |
|---|---|---|
| `validate-manifest` | `<manifest.json> [--config FILE]` | 0 有效；1 列出问题 |
| `verify` | `--task ID --artifact FILE [--verifier sim\|lean] [--config FILE] [--seed-set fixed\|alt] [--attempt-no N] [--snapshot RUN_DIR --seq SEQ_ID [--at NS]]` | 0 接受；1 拒绝或 infra_error，或配置文件无法读取或无效；2 产物无法读取、未知的 `--seed-set`（sim 核验器），或 `--snapshot` 运行目录没有 `library.jsonl` 或其中没有 `--seq` 所指序列的任何库记录；3 缺少 Lean 工具链，或 `lean.enabled` 为 false |
| `replay` | `<run_dir>` | 0 不变量成立且哈希一致；否则 1 |
| `run-arm` | `--config FILE --arm A0\|A1\|A2\|A3\|all [--seed-set fixed\|alt] [--repeat N] [--runs-root DIR] [--crash-after TYPE:N] [--layout on_demand\|prefetch_deps]` | 0 运行已写出且各次重复一致；1 不一致（打印第一条不同的记录），或配置文件无法读取或无效；3 保留臂（A4、B0、B1、M0、M1） |
| `summarize` | `<run_dir>... --out DIR` | 0 汇总已写出；1 拒绝：同一臂有两次运行、保留臂，或清单在因子字段（臂、运行 ID）之外有差异 |

另有全局选项 `--repo-root DIR`（默认为当前目录）。退出码 2 表示用法错误。正常输出中的路径都相对于仓库根目录。错误信息从不给出仓库内文件的绝对路径。读取配置、运行清单、到达清单、题目目录或动作菜单时出错，错误信息用文件的基本名指称该文件，`--snapshot` 和 `summarize` 关于运行目录的错误也是如此；其他信息给出相对于仓库根目录的路径（仓库之外的路径给出基本名，`--artifact` 则照给定的写法给出）。遇到操作系统错误时，错误信息只给出操作系统给出的原因，不给出它的完整消息，因为其中含有绝对路径。

每个运行目录包含：

- `manifest.json`；
- `events.jsonl`、`decisions.jsonl`、`attempts.jsonl`、`feedback.jsonl`、`certificates.jsonl`、`artifacts.jsonl`、`library.jsonl`；
- `hashes.json`：`events`、`decisions`、`attempts`、`feedback`、`certificates`、`library` 的记录哈希，不含主机元数据；
- `config.json`：配置的冻结副本；
- `simulation.json`：资源合计和缓存统计；
- `host.json`：解释器名称和版本、操作系统名称和机器架构（不含主机名、用户名或路径）、墙钟开始和结束时间、实际耗时、重复序号、种子集、布局和状态（`complete`、`crashed` 或 `resumed`），不进入任何哈希。

## 阶段

阶段名称取自实验契约 [docs/experiment_contract.json](docs/experiment_contract.json)。只有第一个阶段已实现。

| 阶段 | 在本仓库中的状态 |
|---|---|
| `fixture_fake_clock` | 已实现。所有结果都是模拟的。 |
| `pinned_lean` | `LeanVerifier` 已写好，纯函数部分有单元测试，但未经 Lean 验证：阶段 `fixture_fake_clock` 不使用 Lean 工具链。`configs/stage1.json` 保持 `lean.enabled: false`，配置加载器拒绝这个阶段。`fixtures/lean/lakefile.lean` 和 `lean-toolchain` 是占位文件；lakefile 把 `RsiLean.Common` 声明为库的根模块，在 `lake build RsiLean` 通过之前未经验证。 |
| `fixed_library_online` | 未在真实核验下实现。A2 只在假时钟下存在。 |
| `verified_library_growth` | 未在真实核验下实现。A3 只在假时钟下存在。 |
| `physical_factorial` | 未实现。B0/B1 为保留臂，只有测试 T08 用到的一个布局开关。 |
| `meta_rule_comparison` | 未实现。M0/M1 为保留臂。 |

A4 臂（屏蔽宏的使用，或冻结选择）以及在线保留集反馈层也是扩展点。它们会抛出 `NotImplementedError`，命令行对它们返回退出码 3。

## 模拟器给出的数字是什么

它们是模拟的夹具结果，不是研究成果。

- 时长由配置中的建模成本常数和 `fixtures/sim/` 下的目标图决定，由假时钟读出。
- 判定来自阶段 1 核验器，标签为 `sim_check`。这个核验器从夹具重建目标，忽略模拟器自己的声明，并用一个新实例复验。它仍然是模拟器，没有任何 Lean 进程参与。
- 不涉及任何语言模型。因此各臂之间的任何差异都来自夹具成本常数和固定的路由规则，而不是任何模型能力。
- 每份汇总都以 `SIMULATED` 横幅开头，以「Not claimed」列表结尾。该列表包含实验契约（[docs/experiment_contract.json](docs/experiment_contract.json)）中的四条禁止性结论，外加「any verified recursive improvement」（任何已验证的递归改进）和「any project result」（任何项目成果）。

`summarize` 根据每臂一次运行写出 `summary.md`（`summary.json` 中是同样的数据），内容如下：

- 保留集上的主对比 A3 - A2：按时独立核验数除以保留集全部到达数，附按源题组和按序列的聚类自助法区间，不计算 p 值；
- 意向处理（intent-to-treat）结果表：保留集（主表）、训练集、`diag_same_source` 各一张，另有一行覆盖全部独立到达（训练集 + 保留集）的次要行。`diag_same_source` 题是同源变体：它们从不被合并进任何结果行、配对对比或自助法区间，其结果只出现在自己的表中。`summary.md` 中的一段说明指出：`diag_same_source` 题与保留集题在同一个评测阶段到达，共用证明器队列和核验器队列，所以一道 `diag_same_source` 题可能推迟某道保留集题的核验：保留集的时间量（排队时间，以及每模拟秒交付数所依据的保留集时间跨度）可能取决于 `diag_same_source` 的到达，而结果行、配对对比和区间从不合并 `diag_same_source`；因此去掉 `diag_same_source` 的到达也可能改变保留集结果，因为被推迟的保留集核验可能错过截止期。（在已提交的夹具下去掉这些到达会怎样，见「用于核对重跑的参考值」。）必需指标 `all_arrived` 给出每个划分的到达数、独立到达数，以及包含 diag 在内的全部到达数。运行级的资源合计（资源向量、冷成本和热成本、`verifier_cpu_ms`、`queued_ms`、`planning_ms`，以及 `summary.json` 中的 `frontier` 行）、宏的计数（其中有按划分的一列）和预算内不可行的题目列表同样包括 diag 题；
- 保留集、训练集和全部独立到达上的配对对比 A1-A0、A2-A1、A3-A2，以及按题族的拆分；
- 冷成本和热成本；
- 训练集 + 保留集上的超时负例。`late_checked`（错过截止期、迟到后核验：Y_t = 0，正确性为正）单独成列。删失类别 `timed_out`、`cancelled`、`not_attempted`、`pending` 的 Y_t 记为零、正确性未知，各自成列，从不在截止期之外算作负例；
- 资源向量（各分量从不相加）、保留集上每模拟秒的交付数，以及训练集 + 保留集上的索引延迟；
- 宏的计数，其中已接受的使用分为跨题（cross-task）、同源复用和划分内复用三类。只有跨题使用（保留集题，且其源题组不是该宏任何来源轨迹的源题组）才能设置 `cross_task_learning` 标志；
- 预算内不可行的题、各个标志和「Not claimed」列表。

## 用于核对重跑的参考值

在已提交的代码、夹具和配置下，重跑会复现下面的值。它们是模拟的夹具结果，抄自上面的命令写出的文件（各运行目录中的 `hashes.json`，以及 `runs/summary-fixed`、`runs/summary-alt` 和 `runs/summary-tight`）。它们是用于核对重跑的值，不是研究成果。

记录哈希（events / decisions，前 16 个十六进制字符；第 0 次与第 1 次重复相同）：

| 臂 | `stage1.json`，种子集 `fixed` | `stage1.json`，种子集 `alt` | `stage1_tight.json`，种子集 `fixed` |
|---|---|---|---|
| A0 | `51111896dedb347e` / `118c3830b84050f3` | `d15242d221fd52c8` / `37aba3f793092937` | `443bf1d584a0abd7` / `a93449fa65b07bc5` |
| A1 | `87d1f6d8bc0165b0` / `473a34cd5675ead2` | `fa1b158451af4437` / `e227936b69e8555f` | `9060571fbb0b1ddc` / `81156df0211c5efc` |
| A2 | `1f77599254b6097b` / `86dfba4356b8e3a6` | `083ecb236c8b9009` / `6da0e67647858e2d` | `855b84d32ac40ef3` / `5b582235019dc738` |
| A3 | `f1ebfa006431d722` / `f4db600c9fa9941a` | `99db5d9027bdc848` / `f9b3bb179e791866` | `c86de53604684f0d` / `ff88450db5b75901` |

第 11 行恢复后的崩溃运行，与 `stage1.json`、种子集 `fixed` 下的 A3 有相同的记录哈希。

汇总中的值（模拟）：

- 每臂的 `all_arrived`，在三份汇总中都相同：保留集 24，训练集 44，`diag_same_source` 52，独立到达（训练集 + 保留集）68，全部到达 120。
- 保留集上的主对比 A3 - A2，在三份汇总中都相同：24 对，增益 0，损失 0，两臂都按时的平局 8，两臂都未按时的平局 16；两个自助法区间都是 [0.0000, 0.0000]（3 个源题组簇，4 个序列簇）。
- 保留集结果表，`stage1.json`，两套种子：A0 有 7 个 `timely_checked`、1 个 `late_checked` 和 16 个 `inapplicable`；A1、A2 和 A3 各有 8 个 `timely_checked` 和 16 个 `inapplicable`。这个 `late_checked` 的到达是 `seq_02` 中的 `ho_det_02`：A0 在 `diag_frob_consec_02` 上的尝试一直占用证明器，直到该题的宽限截止点，所以 `ho_det_02` 在截止期之后才被核验。因此保留集上的 A1 - A0 是 24 对，增益 1，损失 0。在 `stage1_tight.json` 下，每个臂的保留集到达都是 8 个 `timely_checked` 和 16 个 `inapplicable`。
- 标志，三份汇总：`cross_task_learning` 为 `not_reportable`，`learner_gain` 为 `not_reported`。在 `stage1.json` 下（两套种子），A3 的 35 次已接受的宏使用全部是同源复用（24 次在 `diag_same_source` 上，11 次在训练集上），跨题使用为 0。在 `stage1_tight.json` 下，A3 的 10 次已接受的宏使用也全部是同源复用（6 次在 `diag_same_source` 上，4 次在训练集上）。
- 预算内不可行的题，三份汇总：`diag_frob_consec_02`、`diag_frob_units_02` 和 `diag_sq_cube_01`。
- 超时负例（训练集 + 保留集），`stage1.json`：A0 / A1 / A2 / A3 的 `late_checked` 在种子集 `fixed` 下为 14 / 10 / 8 / 9，在种子集 `alt` 下为 14 / 10 / 10 / 11；A0 的计数包括上面那道保留集题 `ho_det_02`。两套种子下，每个臂的所有删失类别都为 0。
- `stage1_tight.json`，种子集 `fixed`，结果表：`timed_out` 在 A0 为 20（训练集 8，`diag_same_source` 12），A1 为 0，A2 和 A3 各为 7（训练集 3，`diag_same_source` 4）；`cancelled` 在 A0 为 4，A1 为 4，A2 为 7，A3 为 6，全部在 `diag_same_source` 上。

还有一个用于核对重跑的值不在任何汇总中（模拟）：从到达清单中去掉所有 `diag_same_source` 到达后，在 `stage1.json` 下每套种子都恰好有一个保留集结果改变（A0、`seq_02`、`ho_det_02`：`late_checked` 变为 `timely_checked`），在 `stage1_tight.json`、种子集 `fixed` 下没有任何改变。`tests/test_acceptance.py`（`DiagRemovalCounterfactual`）在内存中去掉这些到达后重跑每个臂，并检查这一点。

## 安全

- 代码唯一能启动的进程是 `LeanVerifier._run_lean` 中的固定版本 Lean 可执行文件。对它的约束：
  - 命令参数固定（`lean --json -DmaxHeartbeats=<n> Check.lean`），`shell=False`；
  - 环境变量只有 `LEAN_PATH`（Windows 上另加 `SYSTEMROOT`），stdin 关闭；
  - 运行受墙钟超时和输出上限约束，另有 POSIX 上的内存、CPU 时间、进程数和文件大小限制（rlimit），或 Windows 上的内存、CPU 时间和进程数限制（作业对象）；
  - 每次启动前，可执行文件的 SHA-256、`LEAN_PATH` 下 `.olean` 文件树的摘要和 `fixtures/lean/RsiLean/Common.lean` 的 SHA-256 都必须与本地工具链配置一致；否则不启动 Lean，结果为 `infra_error`（可执行文件不符时为 `toolchain_missing`，其余为 `env_changed`）。
- 在本阶段根本不会启动任何进程。
- 只有固定菜单文本能到达 Lean：`LeanVerifier.precheck` 要求 tactic 文本等于固定动作菜单对这些步骤的渲染，且每个槽位值都由目标命题重新推导；本阶段拒绝宏步骤。词法过滤是这道绑定之后的第二层；它不是解析器，本身也不完备。它拒绝 `sorry`、`admit`、`axiom`、`native_decide` 等禁用词；作为独立单词的 `native` 和 `ofReduceNat`；运行繁饰器代码或伸出进程之外的 tactic（`by_elab`、`polyrith`、`bv_decide`、`bv_check`）；tactic 选项词 `config`、`disch` 和 `discharger`；单词 `says`（`X says Y` 会运行写在这个词之后的 tactic `Y`，而开头检查不看那里）；文本中任何位置的 Lean 命令关键字，例如 `def`、`theorem` 和 `end`；所有 `#`、`/-`、字符串或名字字面量、转义标识符和 `$`；以 `unsafe`、`run_`、`simproc` 或 `dsimproc` 开头的标识符；字符字面量；以及白名单之外的 tactic 开头。它在任何括号深度的每个 tactic 块中检查开头：把每个块在 `;`、`<;>`、`<|>` 和换行处切开，并在每个开始一个 case 分支的 `|` 之前切开；分支必须带有 `=>`，`=>` 之后的文本作为一段来检查。它不检查起始于一个没有打开 tactic 块的括号之内的行（项的续行）的第一个记号，也不检查一段中第一个记号之后、或分支的 `=>` 之后第一个记号之后的任何记号（项、引理列表、`at`、`with` 和 `using` 子句，以及除 `config`、`disch`、`discharger` 和单词 `native` 之外的选项名和选项值）；在那里只有禁用词、命令关键字、标识符和字符字面量这几项检查起作用。因此它无法判断，例如，`exact foo bar` 指的是什么。
- 代码从不执行模型生成的 shell，从不加载任意库，也从不对夹具或日志内容求值。不使用网络。Lean 进程本身没有沙箱，因此请在无网络的主机或容器中运行 `pinned_lean` 阶段。
- `tests/test_boundaries.py` 在每次测试运行时检查以下几点：
  - `subprocess` 只出现在 `rsi/verifier.py` 中，`ctypes` 的导入也只出现在那里（用于 Windows 作业对象）；
  - `rsi/` 中没有 `shell=True`、`os.system`、`os.popen`、`eval`、`exec`、`pickle`、socket、URL 客户端、`importlib`、`__import__` 或 numpy；
  - 路由器和宏提议器从不打开隐藏的夹具材料；除 `rsi/theorem.py` 和 `rsi/verifier.py` 外，每个模块只为其白名单内的用途申请隐藏材料的访问权；
  - 每个文本文件都是无 BOM 的 UTF-8，使用 LF 换行并以换行结尾，不含绝对本地路径，也不含构建过程注记。这些检查以及下面可选的拒用词表检查跳过 `.git/` 和 `.gitignore` 忽略的所有路径：任何深度的目录 `runs/`、`__pycache__/`、`build/`、`dist/`、`*.egg-info/`、`.venv/`、`venv/`、`.lake/`、`.idea/` 和 `.vscode/`（不会进入），任何深度的文件 `Thumbs.db`、`desktop.ini` 和 `.DS_Store`，以及本地配置 `configs/*.local.json`。一项测试保证这些跳过规则与 `.gitignore` 的条目双向一致。注记模式不区分大小写（两个标签词和那个缩写除外），包括：文档词 design、report、spec、specification、plan 或 brief 之一（可带复数 s），在同一行 40 个字符以内后接 section 或 `§`，再接一个数字；单词 design 后接一个数字；`§` 和一个数字后接 of the 和一个文档词；单词 review 或 fix 后接 round，或 security 后接 review；标签词 Owner 或 Spec 加冒号，出现在行首（前面可有空格和一串 `#`、`>`、`*`、`-` 或 `//`），或出现在一行中 `#` 或 `//` 之后；大写字母 P 和 R 连写成的完整单词，可带复数 s，或其后紧跟一个数字（只匹配大写）；单词 pull 或 merge，接空白（包括换行）或连字符，再接 request 或 requests（工作流的触发器名称用下划线连接 pull 和 request，不会匹配）；与时间或提交挂钩的状态：when、this、version、was 四个词连写，so 与 far 连写，for 与 now 连写，at 后接 the time of writing，as、of、this 后接 writing、version 或 commit，not 与 yet 之后的 run 或 ran（中间可有 been），夹在 not 与 yet 之间的 run，has、have 或 had 与 not 之后的 run（中间可有 yet），has、have 或 had 与 never 之后的 run、ran、built 或 compiled（中间可有 been），以及五个这类中文短语；以及关于测试所等待的代码的措辞：与 not 和 yet 连用的 implemented 或 generated，未就绪或缺失的 collaborator，以及以 when_implemented 或 when_available 结尾的测试名。存放这些模式的 `tests/test_boundaries.py` 不参与这项检查；
  - 可选地，被跳过的路径之外的文本文件和文件路径都不含一份放在仓库之外的拒用词表中的词。该检查读取环境变量 `RSI_LEAN_DENY_FILE` 指定的文件（每行一个词；忽略字节顺序标记）。匹配不区分大小写：只由字母、数字、`_` 和 `-` 组成的词，必须等于文本中的一个完整记号或记号的一部分。记号在以下位置切开：`_` 和 `-` 处；小写字母与其后的大写字母之间；一串大写字母中、后面跟着小写字母的那个大写字母之前（`HTTPServer` 切成 `HTTP` 和 `Server`）；以及字母与数字之间。这样的词从不按子串匹配；其他词在文本中任何位置出现都算匹配。失败时只报告文件、行号和词表文件中的行号；词表文件无法读取时，失败信息也不给出它的路径。未设置该变量时跳过这项检查。

完整列表和报告问题的方式见 [SECURITY.md](SECURITY.md)。

## 目录结构

- 顶层：`README.md`、`README.zh-CN.md`、`SECURITY.md`、`CITATION.cff`、`LICENSE`、`pyproject.toml`、`.gitignore`（忽略 `runs/`、`__pycache__/`、构建输出 `build/`、`dist/` 和 `*.egg-info/`、虚拟环境 `.venv/` 和 `venv/`、Lake 构建目录 `.lake/`、编辑器文件夹 `.idea/` 和 `.vscode/`、系统文件 `Thumbs.db`、`desktop.ini` 和 `.DS_Store`，以及本地配置 `configs/*.local.json`）和 `.gitattributes`。
- `rsi/`：程序包。
  - `__init__.py` 和 `__main__.py`（`python -m rsi`）。
  - `schema.py`：数据契约。
  - `manifest.py`：冻结清单和摘要。
  - `events.py`：只追加日志、去重和可见性。
  - `theorem.py`：夹具、数据划分和污染检查。
  - `verifier.py`：阶段 1 核验器和固定版本 Lean 核验器。
  - `router.py`：A0–A3 臂。
  - `proposer.py`：宏提议和准入门。
  - `resource.py`：成本、队列和资源计量。
  - `replay.py`：假时钟、模拟器和重放。
  - `metrics.py`：意向处理（intent-to-treat）和配对统计。
  - `cli.py`：各个入口。
- `configs/`：
  - `stage1.json`：A0–A3 共用的冻结配置；
  - `stage1_tight.json`：同一配置，迟到宽限改为 10 毫秒，并在到达后 91 毫秒取消；
  - `arrivals/stage1_sequences.json`：冻结的到达清单；
  - `lean_toolchain.example.json`：阶段 `pinned_lean` 的模板。
- `fixtures/`：见 [fixtures/README.md](fixtures/README.md)。
  - `catalog.json` 和 `actions.json`：题目目录和固定的基础动作菜单；
  - `tasks/<split>/<task_id>/Challenge.lean`、`hidden/<task_id>/Solution.lean` 和 `sim/<task_id>.json`：34 道题（训练集 11，开发集 4，保留集 6，`diag_same_source` 13）的可见命题、隐藏的参考证明和隐藏的目标图；
  - `lean/`：`RsiLean/Common.lean`、`lakefile.lean` 和 `lean-toolchain`；
  - `expected/contrast_fixtures.json`：流程对照（模拟，状态为 `gap`）；`expected/same_source_registry.json`：手工维护的同源登记表，污染检查会读取它；以及一个 `.gitkeep`；
  - `_gen/generate.py`：`fixtures/` 中除 `README.md` 和 `expected/` 以外所有文件的生成器。
- `examples/`：`make_artifacts.py`，以及它写到 `artifacts/` 中供 `verify` 使用的五个产物。
- `tests/`：
  - 各模块的测试：`test_schema.py`、`test_manifest.py`、`test_events.py`、`test_theorem.py`、`test_verifier.py`、`test_fixture_data.py`、`test_resource.py`、`test_replay.py`、`test_replay_timeouts.py`、`test_proposer.py`、`test_router.py`；
  - `test_acceptance.py`：T01–T18、契约中的五项验收检查，以及在真实夹具运行上的检查（答案复用、结果标签、对比夹具、紧预算配置、汇总、重放，以及去掉 `diag_same_source` 到达后的重跑）；
  - `test_cli.py`、`test_cli_messages.py` 和 `test_boundaries.py`；
  - 共用的合成辅助文件：`replay_fakes.py`、`d_fakes.py` 和 `__init__.py`。
- `docs/architecture.md`：需求到代码的对照表，列出各项设计选择及其理由，以及每一项未实现的内容（英文）。
- `docs/experiment_contract.json`：实验契约（阶段、事件类型和排序规则、清单键、必需指标、各臂、主对比、禁止性结论和初始验收检查）。
- `.github/workflows/tests.yml`：CI（其状态见「状态」）。可选的 Lean 任务使用 `.github/scripts/lean_fixture_check.py`。

## 问题

请提交 GitHub issue。

## 许可证

MIT，见 [LICENSE](LICENSE)。版权人以集体名义署为 "The rsi-lean authors"。
