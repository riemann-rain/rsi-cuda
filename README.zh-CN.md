# rsi-lean

[English](README.md)

本仓库以测量 GPU 执行的那个阶段命名（即下文阶段表中的 `physical_factorial`）；程序包和项目的名称是 `rsi-lean`，阶段表列出了哪些阶段已经实现。

一个离线实验框架，用 Python 编写，只依赖标准库。按机械动作说，它做以下几件事：

- 冻结运行清单（manifest）：输入摘要、环境指纹、随机种子、预算、动作菜单和规则摘要。本仓库不使用语言模型，所以没有采样参数。
- 写只追加的 JSONL 日志，事件有稳定 ID，并做去重。
- 在确定性假时钟（fake clock）下，让四个选择臂（A0–A3）处理小型 Lean 4 夹具题。题目目录共有 34 道题；其中 30 道在 4 个序列的每一个中都到达，其余 4 道是开发集题，从不到达：它们由宏准入门使用。
- 模拟器产生的每个证明产物都交给独立核验器检查。
- 离线重放日志，并检查十二条不变量。
- 跨臂写出配对汇总。
- 另有一个独立的工作流，用固定版本的 Lean 4 工具链和固定提交的 Mathlib 检查夹具的参考证明。这项检查只覆盖参考证明：各臂的任何结果都不来自 Lean。

各臂只在一个因素上不同：

| 臂 | 改变的内容 |
|---|---|
| A0 | 题与题之间重置状态 |
| A1 | 固定规则，读取同样的可见历史和实时预算（距该题宽限截止点的剩余时间） |
| A2 | 在固定动作菜单上在线更新 |
| A3 | A2 的选择器，另加宏；宏只有经独立核验后才准入 |

## 状态：阶段 `fixture_fake_clock` 和 `pinned_lean`

- 阶段 `fixture_fake_clock` 已实现。各臂的所有结果都来自假时钟模拟器和夹具真值。无论出现在哪里，都标为模拟：
  - 证据标签为 `sim_attempt`、`sim_check`、`sim_recheck`；
  - 证书带 `"simulated": true`；
  - 每份汇总的第一行是 `SIMULATED` 横幅。
- 阶段 `pinned_lean` 只针对夹具的参考证明实现。Lean 工作流 `.github/workflows/lean.yml` 编译全部 34 个隐藏的参考文件，所用的是固定版本的 Lean 4 工具链和固定提交的 Mathlib。它还把某个臂能复现的 28 个参考证明以及 `native_decide` 陷阱送入固定版本 Lean 核验器（`rsi/verifier.py` 中的 `LeanVerifier`；标签为 `lean_kernel` 和 `lean_recheck`）。任何一个参考证明在这两项检查的任意一项中失败，工作流就失败。工作流某次运行的结果见仓库的 Actions 页面；本仓库的文件不陈述任何一次运行的结果。见下文「Lean 检查」。
- 各臂不使用 Lean。它们的运行使用阶段 1 核验器和假时钟，所以每个结果数字仍然是模拟的，Lean 检查对其中任何一个都不说明什么。

已知缺口（完整列表见 [docs/architecture.md](docs/architecture.md) 第 13、14 节）：

- 各臂的结果是模拟的。A0–A3 的每个计数、比率、对比、区间和成本都来自假时钟和阶段 1 核验器（标签 `sim_check`）。没有任何臂在 Lean 下运行：配置加载器只接受阶段 `fixture_fake_clock`，而 `LeanVerifier` 拒绝宏步骤，所以 A3 的宏也没有一个经过 Lean 检查。
- Lean 检查只覆盖参考证明。它不覆盖各臂的结果，不覆盖任何时长，也不覆盖目标图的 `modeled` 边（目标图在 `fixtures/sim/` 下）：这些边声称某个 tactic 能关闭目标或会卡住，而没有任何检查覆盖这些声称。
- 有六个参考证明在固定菜单路径之外：`ho_norm_01..02` 和 `ho_orbit_01..02`（`binder_cannot_resolve`），以及 `diag_frob_units_01..02`（`outside_base_menu`）。`LeanVerifier` 只接受固定菜单文本，所以 Lean 工作流直接编译它们的隐藏文件，却无法把它们送入核验器；也没有任何臂能复现它们。
- 没有任何保留集题族是迁移探针。没有保留集题能使用宏，所以按构造，主对比 A3 - A2 在保留集上没有可以记录的宏使用。在每份汇总中，它在保留集上都是 24 对，增益 0、损失 0（两臂都按时的平局 8，两臂都未按时的平局 16）（模拟）。替代项提议器，即确定性绑定器 `theorem.resolve_binding`，只覆盖训练集和开发集的命题形状，而基础动作菜单中也没有只被保留集参考证明使用的步骤。三个保留集题族各自属于以下两种角色之一（见 [fixtures/README.md](fixtures/README.md)）：
  - `fam_ho_det` 是对照题族。它只能通过训练参考路径也在用的一个通用基础动作关闭：`ring_close`（`tr_ring` 的参考动作）。
  - `fam_ho_norm` 和 `fam_ho_orbit` 是不变量题族，它们的参考路径任何臂都无法复现（`binder_cannot_resolve`）。
- `fixtures/expected/contrast_fixtures.json` 中的对比夹具记录了一个缺口。可以尝试的成本设置是该文件中一份固定的清单，任何结果都不得增补或重排这份清单。其中没有一个设置能让每个对比都同时得到一个正例和一个负例训练题，所以夹具保留基线成本常数；在这组常数下，A2-A1 和 A3-A2 没有正例。
- 保留集题族的选取只能依据其结构（来源和模板；对不变量题族，还有步映射和守恒量），任何模拟结果都不得作为依据。`fam_ho_norm` 和 `fam_ho_det` 就是按这条规则确定的。四个原保留集题族在数学实质上是某个训练或开发题族的变体，因此以新 ID 与同源变体列在一起：`ho_cube_01..02` 现为 `diag_sq_cube_01..02`（`ZMod 9` 和 `ZMod 7` 中的立方：把 `dev_sq` 的剩余表换了指数；`diag_sq_cube_02` 同时也是因式分解后的 `tr_frob_02`，见下一条），`ho_frob_01..02` 现为 `diag_frob_units_01..02`（单位群形式的费马小定理；`tr_frob` 把它写成 `x ^ p = x`），`ho_ring_01` 现为 `diag_ring_diffsq_01`（平方差，与 `tr_ring` 的恒等式一样是特殊乘积恒等式），`ho_consec_01..02` 现为 `diag_frob_consec_01..02`。令 y = x + 1，命题 `∀ x : ZMod 6, x * (x + 1) * (x + 2) = 0` 说的就是 y ^ 3 = y，即对 3 和对 2 的费马小定理合在一起，而这正是 `tr_frob` 的来源；命题 `∀ x : ZMod 24, x * (x + 1) * (x + 2) * (x + 3) = 0` 说的是 `ZMod 24` 的每个单位的平方都是 1，即单位群形式的对 3 的费马小定理与 `dev_sq_02` 的表中奇数行合在一起。这两次调整都只依据命题本身：任何结果都不得影响一道题列在哪个划分中。手工维护的登记表 `fixtures/expected/same_source_registry.json` 使得：只要某个保留集命题在污染检查的四种比较（普通、带符号常数、规范化、数字记为原子）中的任何一种下与登记过的同源命题相同，污染检查就会失败；因此要把这些题目移回保留集，必须有意删除对应的登记条目。
- 有些题族在数学上的关系是它们的标签看不出来的。[fixtures/README.md](fixtures/README.md)（「Relations between families」一节）逐条记录了这些关系及其理由：`dev_walk`、`tr_piles` 和 `tr_affine` 基于同一个理由，所以 A3 的宏满足「两个不同来源」和「通过开发集准入」这两个条件只是就标签而言；`ho_norm` 依赖 `ho_det_01` 的行列式恒等式，而按源题组的自助法把它们的源题组当作两个独立的簇，并且它的不变性是 `dev_walk`、`tr_piles` 和 `tr_affine` 共有的那个理由的乘法类比；`ho_orbit` 守恒的是 `tr_piles` 的那个量；两道原 `ho_consec` 题重述的是 `tr_frob` 的数学内容，这就是两者都列为 `diag_same_source` 题的原因；`diag_sq_cube_02` 也是因式分解后的 `tr_frob_02`，因为 x (x ^ 3 - 1) (x ^ 3 + 1) = x ^ 7 - x，而 `ZMod 7` 是域。代码不依据前三条关系做任何处理，所以没有任何报告的数字反映它们。依据它们处理会改变数字（模拟）：
  - 把 `tr_affine` 和 `tr_piles` 的父轨迹算作同一个来源，A3 的多步宏的父轨迹就达不到 `min_sources = 2`，A3 因而不准入任何宏。
  - 把 `ho_norm` 和 `ho_det` 的源题组合并，保留集上就只剩 2 个源题组簇，而不是 3 个。在 `configs/stage1.json` 下（每套种子），保留集上 A1 - A0 的按源题组区间随之从 [0.0000, 0.1250] 变窄为 [0.0000, 0.0625]。在 `configs/stage1_tight.json` 下没有任何区间变窄：那里 A1 - A0 在保留集上既无增益也无损失，该区间是 [0.0000, 0.0000]，无论按 3 个簇还是按 2 个簇计算。
  - 在上述每种情形下，主对比的区间都保持为 [0.0000, 0.0000]。
- 结构性污染检查只比较命题的形状，因此发现不了在实质上改写过的命题，例如因式分解后的形式或换元后的形式；已知的情形由标签和同源登记表记录。
- `LeanVerifier` 所设限制在 POSIX 上的行为，只有 Lean 工作流会实际用到。在 POSIX 上，这些限制是 rlimit，在 Lean 启动之前于子进程中设置。测试套件检查它们的取值，并在 POSIX 上检查这些限制名是否存在；没有工具链记录时，它不启动任何进程。因此只有在 Lean 工作流中（Linux 上）才有 Lean 进程在这些限制下运行。没有任何工作流在 macOS 上启动 Lean，也没有任何工作流在 Windows 上启动 Lean；在 Windows 上，这些限制由作业对象施加。
- Lean 工作流并没有固定它下载的所有内容。安装脚本按提交和 SHA-256 固定，工具链按名称固定，Mathlib 按提交固定；但该脚本下载的是运行时最新的 elan 发行版，工具链压缩包和 Mathlib 的构建缓存也都没有与摘要比对。工作流报告中的工具链记录说明一次运行实际用了什么。
- 本仓库的文件不陈述任何一次工作流运行的结果。测试工作流和 Lean 工作流在某个提交上的结果，见仓库的 Actions 页面。

## 环境要求

Python 3.10 或更高版本。无需安装任何东西，本软件包也不会下载任何东西。只有 Lean 检查需要更多：elan、固定版本的 Lean 工具链，以及 Mathlib 及其构建缓存，这些都由 Lean 工作流下载（见「Lean 检查」）。所有命令都在仓库根目录运行。

测试工作流 `.github/workflows/tests.yml` 在 Linux、macOS 和 Windows 上运行 CPython 3.12，并在 Linux 上运行 CPython 3.10。Lean 工作流在 Linux 上运行。

`-X utf8` 让各平台的文件读写都用 UTF-8。`-B` 避免在仓库中生成 `__pycache__`。

## 快速开始

表中的时间是单次运行的粗略墙钟时间，仅供参考。它们随机器和 Python 版本而变。

| # | 命令 | 时间 | 作用 |
|---|---|---|---|
| 1 | `python -X utf8 -B -m unittest discover -s tests -t .` | 85 秒 | 484 个测试，输出 `OK (skipped=3)`。跳过的是实时 Lean 测试（它需要一份工具链记录，见「工具链记录」）、一个平台相关的进程限制测试（Windows 上跳过 POSIX rlimit 测试，其他平台跳过 Windows 作业对象测试），以及可选的拒用词表检查（只有设置了 `RSI_LEAN_DENY_FILE` 才运行，见「安全」）。有可用的工具链记录时，实时 Lean 测试会启动两个 Lean 进程，测试套件输出 `OK (skipped=2)`。 |
| 2 | `python -X utf8 -B -m rsi run-arm --config configs/stage1.json --arm all --seed-set fixed --repeat 2` | 10 秒 | 8 次运行：A0–A3 各重复两次，每次约 1 秒。对每个臂比较第 0 次与第 1 次重复的记录哈希。 |
| 3 | `python -X utf8 -B -m rsi run-arm --config configs/stage1.json --arm all --seed-set alt --repeat 2` | 10 秒 | 同上，换用第二套种子。 |
| 4 | `python -X utf8 -B -m rsi replay runs/A3-fixed-77365ff40b4f-r0` | 0.6 秒 | 从日志重建这次运行，检查不变量 I1–I12，并重算哈希。 |
| 5 | `python -X utf8 -B -m rsi validate-manifest runs/A3-fixed-77365ff40b4f-r0/manifest.json` | 0.2 秒 | 根据磁盘上的文件重算清单中的每个摘要。 |
| 6 | `python -X utf8 -B -m rsi summarize runs/A0-fixed-77365ff40b4f-r0 runs/A1-fixed-77365ff40b4f-r0 runs/A2-fixed-77365ff40b4f-r0 runs/A3-fixed-77365ff40b4f-r0 --out runs/summary-fixed` | 0.6 秒 | 写出 `summary.json` 和 `summary.md`。 |
| 7 | `python -X utf8 -B -m rsi summarize runs/A0-alt-77365ff40b4f-r0 runs/A1-alt-77365ff40b4f-r0 runs/A2-alt-77365ff40b4f-r0 runs/A3-alt-77365ff40b4f-r0 --out runs/summary-alt` | 0.6 秒 | 同上，针对种子集 `alt` 的运行。 |
| 8 | `python -X utf8 -B -m rsi verify --task tr_ring_01 --artifact examples/artifacts/accept_tr_ring_01.json` | 0.2 秒 | 用阶段 1 核验器检查一个产物。退出码 0（接受）。 |
| 9 | `python -X utf8 -B -m rsi verify --task tr_frob_01 --artifact examples/artifacts/t12b_native_decide_tr_frob_01.json` | 0.2 秒 | 退出码 1：拒绝，理由 `forbidden_axiom`。 |
| 10 | `python -X utf8 -B -m rsi verify --task tr_ring_01 --artifact examples/artifacts/accept_tr_ring_01.json --verifier lean` | 0.2 秒 | 没有工具链记录时：退出码 3，`toolchain_missing`，不启动任何进程。当 `RSI_LEAN_TOOLCHAIN_FILE` 指向一份可用的记录时，该命令启动两个 Lean 进程（每个需要几十秒），并以退出码 0 结束，标签为 `lean_kernel` 和 `lean_recheck`，且 `"simulated": false`（见「工具链记录」）。 |
| 11 | `python -X utf8 -B -m rsi run-arm --config configs/stage1.json --arm A3 --repeat 2 --runs-root runs/crash-demo --crash-after validation_finished:3` | 3 秒 | 第 0 次重复在第三个 `validation_finished` 事件后崩溃，随后恢复，再与第 1 次重复比较。恢复后的运行的 `host.json` 状态为 `resumed`。 |
| 12 | `python -X utf8 -B -m rsi run-arm --config configs/stage1_tight.json --arm all --seed-set fixed --repeat 2 --runs-root runs/tight` | 10 秒 | 紧预算配置（见下面的说明）：8 次运行，按第 2 行的方式比较各次重复。 |
| 13 | `python -X utf8 -B -m rsi summarize runs/tight/A0-fixed-de58d2278d4f-r0 runs/tight/A1-fixed-de58d2278d4f-r0 runs/tight/A2-fixed-de58d2278d4f-r0 runs/tight/A3-fixed-de58d2278d4f-r0 --out runs/summary-tight` | 0.6 秒 | 写出紧预算运行的汇总。 |

关于这些命令：

- 运行目录名为 `<arm>-<seed set>-<config digest>-r<repeat>`（臂、种子集、配置摘要、重复序号）。`77365ff40b4f` 是 `configs/stage1.json` 的摘要，`de58d2278d4f` 是 `configs/stage1_tight.json` 的摘要。文件解析后的内容改动时，对应摘要会变。`run-arm` 会打印准确的目录名。
- `configs/stage1_tight.json` 是 `configs/stage1.json` 改了两处预算的版本：迟到宽限从 200 毫秒改为 10 毫秒；另加一条取消策略，在到达后 91 毫秒触发，即宽限截止点（80 毫秒截止期加 10 毫秒宽限）之后 1 毫秒。到宽限截止点仍在运行的尝试以 `timed_out` 结束，到 91 毫秒仍在等待核验结论的尝试以 `cancelled` 结束，所以两种结果都会在真实夹具上出现。A1–A3 在到达时看到的实时预算是 90 毫秒，而不是 280 毫秒。在固定种子的运行中，`cancelled` 只出现在 `diag_same_source` 题上。
- 运行输出写入 `runs/`，git 忽略这个目录。上面的命令可以重新生成它，所以不经 git 复制这个文件夹时请把它排除在外（`git archive` 会排除它）。
- 用阶段 1 核验器检查时，`examples/artifacts/` 中的其余示例产物给出下列拒绝，退出码都是 1：
  - `wrong_goal_tr_affine_01.json`：`wrong_goal`；
  - `missing_proof_tr_ring_01.json`：`missing_proof`；
  - `env_changed_tr_affine_01.json`：`env_mismatch`。

  按文件名使用 `--task tr_affine_01` 或 `--task tr_ring_01`。
- 重新生成示例产物：`python -X utf8 -B examples/make_artifacts.py`。重新生成夹具：`python -X utf8 -B fixtures/_gen/generate.py --out fixtures`。两者都与已提交文件逐字节一致。

## 五个入口（`python -m rsi`）

| 命令 | 参数 | 退出码 |
|---|---|---|
| `validate-manifest` | `<manifest.json> [--config FILE]` | 0 有效；1 列出问题 |
| `verify` | `--task ID --artifact FILE [--verifier sim\|lean] [--config FILE] [--seed-set fixed\|alt] [--attempt-no N] [--snapshot RUN_DIR --seq SEQ_ID [--at NS]]` | 0 接受；1 拒绝或 infra_error，或配置文件无法读取或无效；2 产物无法读取、未知的 `--seed-set`（sim 核验器），或 `--snapshot` 运行目录没有 `library.jsonl` 或其中没有 `--seq` 所指序列的任何库记录；3 使用 `--verifier lean` 而没有可用的工具链记录（见「工具链记录」） |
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

阶段名称取自实验契约 [docs/experiment_contract.json](docs/experiment_contract.json)。第一个阶段已实现，第二个阶段只针对夹具的参考证明实现，其余阶段是扩展点。

| 阶段 | 在本仓库中的状态 |
|---|---|
| `fixture_fake_clock` | 已实现。所有结果都是模拟的。 |
| `pinned_lean` | 只针对夹具的参考证明实现。Lean 工作流在固定版本的工具链下编译全部 34 个隐藏的参考文件，并把某个臂能复现的 28 个参考证明以及 `native_decide` 陷阱送入 `LeanVerifier`；提供工具链记录时，`verify --verifier lean` 可以检查单个产物。没有任何臂在 Lean 下运行：每个已提交的配置都保持 `lean.enabled: false`，配置加载器拒绝这个阶段，`LeanVerifier` 也拒绝宏步骤。所以每个结果数字仍然是模拟的。 |
| `fixed_library_online` | 未在真实核验下实现。A2 只在假时钟下存在。 |
| `verified_library_growth` | 未在真实核验下实现。A3 只在假时钟下存在。 |
| `physical_factorial` | 未实现。B0/B1 为保留臂，只有测试 T08 用到的一个布局开关。没有任何东西测量 GPU 执行：GPU 和设备指标报告为 `not_measured`。 |
| `meta_rule_comparison` | 未实现。M0/M1 为保留臂。 |

A4 臂（屏蔽宏的使用，或冻结选择）以及在线保留集反馈层也是扩展点。它们会抛出 `NotImplementedError`，命令行对它们返回退出码 3。

## Lean 检查（阶段 `pinned_lean`）

Lean 工作流 `.github/workflows/lean.yml` 用 Lean 4 工具链检查夹具的参考证明。它在手动触发时运行，也在每次改动了 `fixtures/`、`rsi/`、`.github/scripts/` 或该工作流文件的推送时运行。它只有一个作业 `lean`，在 `ubuntu-latest` 上运行，时间上限为 240 分钟：

1. 用安装脚本 `elan-init.sh` 安装 elan，不设默认工具链。该脚本在一个固定的提交处取得，并在运行之前用 `sha256sum -c` 与固定的哈希比对。
2. 在检出目录之外写出一个 Lake 项目（`.github/scripts/lean_fixture_check.py prepare`）：它是 `fixtures/lean/` 的副本，其中的 `<pinned>` 标记（在 lakefile 和 `lean-toolchain` 中）已被填入。已提交的文件从不被改动。
3. 在该项目中运行 `lake update`、`lake exe cache get` 和 `lake build RsiLean`。elan 下载固定版本的工具链，Lake 取得固定提交处的 Mathlib 及其依赖，以及 Mathlib 的构建缓存，并构建共享模块 `RsiLean.Common`。
4. 核验器检查（`lean_fixture_check.py check`）。对于参考证明能被某个臂复现的每道题，其参考路径由固定动作菜单渲染出来，并送入 `LeanVerifier`：共 28 个参考证明。每一个都必须被两个各自独立的 Lean 进程接受，合计 56 次 Lean 编译。`native_decide` 陷阱（属于 `tr_frob_01`）也被送入，并且必须被拒绝；词法层在任何进程启动之前就拒绝它。这样共有 29 个用例。其余 6 个参考证明连同各自的原因码列在 `not_sent` 下：`ho_norm_01..02` 和 `ho_orbit_01..02`（`binder_cannot_resolve`），以及 `diag_frob_units_01..02`（`outside_base_menu`）。
5. 直接编译。每个 `fixtures/hidden/<task_id>/Solution.lean`（共 34 个）都原样用 `lake env lean` 编译，每次两个文件。只有当 Lean 以状态 0 退出且不输出任何内容时，文件才算通过，所以警告和错误一样会使这一步失败。能覆盖那 6 个参考证明（`not_sent` 列表中的那些）的只有这一步。第 4 步失败之后，这一步仍会运行。
6. 把报告目录作为产物 `lean-report` 上传，并检查检出目录没有变化。

各项固定值在工作流文件的 `env` 块中：

| 名称 | 值 | 固定的内容 |
|---|---|---|
| `ELAN_INIT_COMMIT` | `71ddc66336d0dae1d86489eac2f90f6484c1cc20` | `leanprover/elan` 的提交（标签 `v3.1.1`），`elan-init.sh` 在该提交处取得 |
| `ELAN_INIT_SHA256` | `f5d473c923c093759ae3839073bec2a58e82cb8bc0e4083930e76090da75b310` | 该脚本的 SHA-256 |
| `LEAN_TOOLCHAIN` | `leanprover/lean4:v4.15.0` | Lean 工具链（按名称） |
| `MATHLIB_REV` | `9837ca9d65d9de6fad1ef4381750ca688774e608` | `leanprover-community/mathlib4` 的提交（标签 `v4.15.0`） |

工作流的每个 action 都固定到其发行标签对应的完整提交 SHA。哪些内容没有固定，见上文「已知缺口」。

失败在工作流日志中的样子：

- 当安装脚本与固定的哈希不同时，第 1 步停在 `sha256sum -c`。
- 在第 4 步中，结果与预期不同的用例是一行带 `UNEXPECTED` 标记的输出，后面跟着该用例的诊断信息和 Lean 的输出；最后一个用例之后，这一步以退出码 1 结束。退出码 2 表示配置问题，例如某个库路径条目不是目录，或某个被导入的模块没有 `.olean` 文件；这时不发送任何内容。退出码 3 表示找不到 Lean 可执行文件。
- 在第 5 步中，有错误或警告的文件输出为 `FAIL  <task_id>`，后面跟着 Lean 的消息；所有文件处理完之后，这一步失败。

这项检查不覆盖的内容：

- 各臂的结果。没有任何臂在 Lean 下运行，所以运行目录或汇总中的每个结果数字仍然是模拟的。
- 目标图的 `modeled` 边（声称某个 tactic 能关闭目标或会卡住），以及所有时长。
- 宏步骤。`LeanVerifier` 拒绝它们，所以 A3 的宏没有一个经过 Lean 检查。
- 那 6 个参考证明（`not_sent` 列表中的那些）的核验器路径：它们被直接编译，但不可能有带 `lean_kernel` 标签的证书。

`fixtures/catalog.json` 为每道题记录两项检查中哪些适用（字段 `lean_check`）：`verifier_and_direct` 用于 28 道题（第 4 步的那些），`direct_only` 用于另外 6 道题（只有第 5 步能覆盖它们）。这个值说的是机制，不记录任何一次运行的结果。`fixtures/` 下的每个 Lean 文件都以一行 `-- lean_check:` 开头：隐藏的参考文件带有所属题目的目录值，挑战文件带单词 `none`，`Common.lean` 和 lakefile 带单词 `lake_build`。见 [fixtures/README.md](fixtures/README.md) 的「Lean checks」一节。

### 手动运行检查

需要 `PATH` 上有 elan，`lake update` 和 `lake exe cache get` 需要联网，还需要数 GB 的磁盘空间：在这些固定版本下，库路径中的 `.olean` 文件合计约 4.5 GiB。在仓库根目录运行这些命令。`--out` 必须指向检出目录之外的一个新目录或空目录。`check` 命令是 56 次 Lean 编译；一次编译需要几十秒，其中大部分用于导入 Mathlib。只想检查少数用例时加上 `--only`。

Linux 和 macOS：

```
python -X utf8 -B .github/scripts/lean_fixture_check.py prepare --out ../lean-project --toolchain leanprover/lean4:v4.15.0 --mathlib-rev 9837ca9d65d9de6fad1ef4381750ca688774e608
(cd ../lean-project && lake update && lake exe cache get && lake build RsiLean)
python -X utf8 -B .github/scripts/lean_fixture_check.py check --project ../lean-project --lean "$(cd ../lean-project && elan which lean)" --report ../lean-report --timeout-s 300 --memory-bytes 17179869184
```

Windows（PowerShell）：

```
python -X utf8 -B .github/scripts/lean_fixture_check.py prepare --out ..\lean-project --toolchain leanprover/lean4:v4.15.0 --mathlib-rev 9837ca9d65d9de6fad1ef4381750ca688774e608
Push-Location ..\lean-project
lake update
lake exe cache get
lake build RsiLean
$lean = elan which lean
Pop-Location
python -X utf8 -B .github/scripts/lean_fixture_check.py check --project ..\lean-project --lean $lean --report ..\lean-report --timeout-s 300 --memory-bytes 17179869184
```

Lean 工作流在 Linux 上运行这些步骤。没有任何工作流在 macOS 或 Windows 上运行它们（见「已知缺口」）。

要像第 5 步对全部 34 个文件所做的那样直接编译单个隐藏文件，在项目目录中运行 `lake env lean <checkout>/fixtures/hidden/tr_ring_01/Solution.lean`，把 `<checkout>` 换成检出目录的路径。命令不输出任何内容并以状态 0 退出，就说明该文件通过编译。

辅助脚本自己不启动任何进程：Lean 由 `LeanVerifier` 启动，上面的 `lake` 和 `elan` 命令由你自己运行。它有两个子命令：

| 子命令 | 选项 | 退出码 |
|---|---|---|
| `prepare` | `--out DIR --toolchain NAME --mathlib-rev REV` | 0 项目已写出；2 拒绝：`--out` 位于检出目录之内，或不是新目录或空目录，或某个值不是工具链名称或修订名称 |
| `check` | `--project DIR --lean FILE --report DIR [--lean-path LIST] [--only TASK[,TASK...]] [--write-toolchain FILE] [--max-heartbeats N] [--timeout-s N] [--memory-bytes N] [--output-bytes N]` | 0 所选的每个用例都符合预期；1 有用例的结果与预期不同；2 用法或配置错误，不发送任何内容；3 Lean 可执行文件不可用 |

`check` 的选项：

- `--lean FILE`：工具链自带的 `lean` 可执行文件，即在项目内运行 `elan which lean` 所输出的那个，而不是同名的 elan 代理。不带 `--lean-path` 时，代理会被拒绝，退出码为 2，因为工具链的库目录是在可执行文件旁边查找的。
- `--lean-path LIST`：可选。不带它时，库路径由项目推导：先是 `.lake/packages/<name>/.lake/build/lib`（`lake-manifest.json` 中的每个包各一项，按清单顺序），然后是 `.lake/build/lib`，最后是 `lib/lean`（位于 `bin` 目录旁边，即 `--lean` 所在的目录旁边）。带上它时，其值按平台的路径分隔符切开，每个相对条目都相对于 `--project` 解析，也就是 `lake env` 输出其条目时所相对的目录。在 Linux 和 macOS 上，`--lean-path "$(cd ../lean-project && lake env printenv LEAN_PATH)"` 按 Lake 的顺序传入同样的目录。无论哪种方式，每个条目都必须是已存在的目录。唯一的例外是清单中某个没有构建输出的包的构建目录：它被略去，并在报告的 `lean_path_not_built` 下列出。检查文件导入的每个模块，都必须在某个条目下有对应的 `.olean` 文件。条目的顺序是记录的一部分：同样的目录换一种顺序，会得到另一个 `.olean` 摘要和另一个环境指纹。
- `--only TASK[,TASK...]`：只保留所列题目的用例；陷阱是 `tr_frob_01` 的一个用例。未知的题目 ID 是用法错误。
- `--write-toolchain FILE`：同时写出工具链记录（见下一节）。
- `--timeout-s N`（默认 60）、`--memory-bytes N`（默认 4294967296）和 `--output-bytes N`（默认 1048576）是每个 Lean 进程的限制，`--max-heartbeats N`（默认 200000）是 Lean 的 `maxHeartbeats`。工作流传入 `--timeout-s 300 --memory-bytes 17179869184`：在 POSIX 上，内存限制约束的是地址空间，而 Lean 把它导入的 `.olean` 文件映射到地址空间中。

`check` 把 `lean_report.json` 写入报告目录：每个用例的判定、没有发送的题目、不含本地路径的工具链记录，以及每次 Lean 编译的墙钟时间。每个用例的检查文件保存在同一目录的 `work/` 下。对于结果与预期不同的用例，Lean 自己的输出只打印到终端。

### 工具链记录

`LeanVerifier` 只在有工具链记录时才启动 Lean。记录包括：可执行文件的路径和 SHA-256、工具链名称、Mathlib 提交、`lake-manifest.json` 的哈希、库路径及其 `.olean` 摘要、`fixtures/lean/RsiLean/Common.lean` 的 SHA-256、Lean 的 `maxHeartbeats`，以及各项限制。`configs/lean_toolchain.example.json` 是模板，其中的占位符会被拒绝；`check --write-toolchain FILE` 写出一份填好的记录。记录中含有本地路径。请把它放在仓库目录树之外，或放在 `configs/<name>.local.json` 中（git 忽略这类文件）；在检出目录之内，`--write-toolchain` 不接受其他位置。

记录中的库路径必须全部是已存在目录的绝对路径。`LeanVerifier` 在一个全新的工作目录中启动 Lean，相对条目在那里指不到任何东西，所以对于含有相对条目或不存在的条目的记录，它在任何进程启动之前就拒绝：结果为 `infra_error`，原因为 `toolchain_missing`，详情形如 `lean_path_invalid: entry 2 of 3 is not an absolute path`。辅助脚本在构建记录之前，先把相对的 `--lean-path` 条目相对于 `--project` 解析。

环境变量 `RSI_LEAN_TOOLCHAIN_FILE` 指定磁盘上任意位置的一份记录（在 PowerShell 中：`$env:RSI_LEAN_TOOLCHAIN_FILE = '<file>'`）。有两处读取它：

- `python -m rsi verify --verifier lean`（快速开始的第 10 行）。这个变量是这条路径的开关：设置之后，记录从该文件读取，不再查看 `lean.enabled`。不设置时，读取的是配置中 `lean.toolchain_config` 所指的记录，并且 `lean.enabled` 必须为 true，而配置加载器对阶段 `fixture_fake_clock` 拒绝这一点；所以命令以退出码 3 结束。退出码 3 时输出一行 JSON，其中 `kernel_verdict` 为 `infra_error`，`reason_code` 为 `toolchain_missing`，`detail` 不含任何路径，另有一条说明：没有启动任何进程。记录不可用时结果相同：文件无法读取或被拒绝，可执行文件不存在或与记录的 SHA-256 不符，或库路径有上面所说的问题。
  - 带有该配置的模拟环境指纹的产物（除 `env_changed_tr_affine_01.json` 外的每个示例产物都是如此），按同样的步骤和文本、改盖 Lean 环境指纹后检查；stderr 上有一条说明指出这一点。带有其他指纹的产物按原样检查。
  - 在这条路径上，`accept_tr_ring_01.json` 是唯一能到达 Lean 的示例产物。其余的在任何进程启动之前就被拒绝，退出码都是 1：`t12b_native_decide_tr_frob_01.json` 的理由是 `forbidden_token`（阶段 1 核验器给出的是 `forbidden_axiom`），`wrong_goal_tr_affine_01.json` 是 `wrong_goal`，`missing_proof_tr_ring_01.json` 是 `missing_proof`，`env_changed_tr_affine_01.json` 是 `env_mismatch`。
  - 检查文件写在 `runs/verify/` 下。
- 实时 Lean 测试（`tests/test_verifier.py` 中的 `LeanVerifierLiveTests`）。它读取这个变量，否则读取 `configs/lean_toolchain.local.json`；两者都没有时跳过。它送入 `native_decide` 陷阱（必须在任何进程启动之前被拒绝）和 `tr_ring_01` 的参考证明（必须被两个 Lean 进程接受）。变量所指的记录必须可用：否则测试失败，失败信息给出原因，从不给出文件。`configs/lean_toolchain.local.json` 不可用时，测试被跳过，并给出原因。

## 模拟器给出的数字是什么

它们是模拟的夹具结果，不是研究成果。

- 时长由配置中的建模成本常数和 `fixtures/sim/` 下的目标图决定，由假时钟读出。
- 判定来自阶段 1 核验器，标签为 `sim_check`。这个核验器从夹具重建目标，忽略模拟器自己的声明，并用一个新实例复验。它仍然是模拟器，没有任何 Lean 进程参与。对参考证明的 Lean 检查并不改变这一点：运行目录或汇总中的任何数字都不来自 Lean。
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
| A0 | `2bb533cfdb080748` / `118c3830b84050f3` | `b708a6e27e6a99ee` / `37aba3f793092937` | `53d1e12e24ec44f6` / `a93449fa65b07bc5` |
| A1 | `4412e12b392e6378` / `5b4e89013424d4f6` | `89ca63401e648e95` / `3818d35c4d520124` | `f6e24fc6d1c1c028` / `6388aafb7a7223d6` |
| A2 | `9ad0015bdc05eaa7` / `6e388c32ea9b3e74` | `9f36d0350a6da52c` / `1e3684e12ebd242a` | `106ddae4766c4637` / `331feebd5142ee03` |
| A3 | `c8760a315985f733` / `d7613027dd7c3a08` | `3ab0330ef4f99c84` / `fe3a453a80300de4` | `a3d9c309e9404a5b` / `186a261bf0a33323` |

第 11 行恢复后的崩溃运行，与 `stage1.json`、种子集 `fixed` 下的 A3 有相同的记录哈希。

汇总中的值（模拟）：

- 每臂的 `all_arrived`，在三份汇总中都相同：保留集 24，训练集 44，`diag_same_source` 52，独立到达（训练集 + 保留集）68，全部到达 120。4 个序列各有 30 次到达：保留集题 6 道，训练集题 11 道，`diag_same_source` 题 13 道。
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
  - 每次启动前，可执行文件的 SHA-256、`LEAN_PATH` 下 `.olean` 文件树的摘要和 `fixtures/lean/RsiLean/Common.lean` 的 SHA-256 都必须与工具链记录一致，记录中的每个库路径条目也都必须是已存在目录的绝对路径；否则不启动 Lean，结果为 `infra_error`（可执行文件或库路径有问题时为 `toolchain_missing`，两个摘要不符时为 `env_changed`）。
- 各臂的任何运行都不启动进程：`run-arm`、`replay`、`summarize`、`validate-manifest` 以及使用阶段 1 核验器的 `verify` 都到不了 `LeanVerifier`。Lean 只在三处启动，每一处都需要工具链记录：`verify --verifier lean`、实时 Lean 测试，以及 Lean 工作流的辅助脚本（见「Lean 检查」）。
- 只有固定菜单文本能到达 Lean：`LeanVerifier.precheck` 要求 tactic 文本等于固定动作菜单对这些步骤的渲染，且每个槽位值都由目标命题重新推导；它拒绝宏步骤。词法过滤是这道绑定之后的第二层；它不是解析器，本身也不完备。它拒绝 `sorry`、`admit`、`axiom`、`native_decide` 等禁用词；作为独立单词的 `native` 和 `ofReduceNat`；运行繁饰器代码或伸出进程之外的 tactic（`by_elab`、`polyrith`、`bv_decide`、`bv_check`）；tactic 选项词 `config`、`disch` 和 `discharger`；单词 `says`（`X says Y` 会运行写在这个词之后的 tactic `Y`，而开头检查不看那里）；文本中任何位置的 Lean 命令关键字，例如 `def`、`theorem` 和 `end`；所有 `#`、`/-`、字符串或名字字面量、转义标识符和 `$`；以 `unsafe`、`run_`、`simproc` 或 `dsimproc` 开头的标识符；字符字面量；以及白名单之外的 tactic 开头。它在任何括号深度的每个 tactic 块中检查开头：把每个块在 `;`、`<;>`、`<|>` 和换行处切开，并在每个开始一个 case 分支的 `|` 之前切开；分支必须带有 `=>`，`=>` 之后的文本作为一段来检查。它不检查起始于一个没有打开 tactic 块的括号之内的行（项的续行）的第一个记号，也不检查一段中第一个记号之后、或分支的 `=>` 之后第一个记号之后的任何记号（项、引理列表、`at`、`with` 和 `using` 子句，以及除 `config`、`disch`、`discharger` 和单词 `native` 之外的选项名和选项值）；在那里只有禁用词、命令关键字、标识符和字符字面量这几项检查起作用。因此它无法判断，例如，`exact foo bar` 指的是什么。
- 代码从不执行模型生成的 shell，从不加载任意库，也从不对夹具或日志内容求值。本软件包不使用网络；只有 Lean 工作流会下载东西，下载的内容列在 [SECURITY.md](SECURITY.md) 中。Lean 进程本身没有沙箱：它拥有启动它的账户的网络和文件访问权限。在这一点要紧的场合，请在无网络的主机或容器中运行它。Lean 工作流在托管的运行器上运行它，所用令牌只能读取仓库内容。
- `tests/test_workflows.py` 把两个工作流文件当作文本读取。它检查触发器、作业名和只读令牌；检查每个 action 都固定到一个 40 位十六进制的提交并注明其标签，且在两个文件中固定到同一个提交；检查 Lean 工作流在一个 40 位十六进制的提交处取得安装脚本，在运行之前用一个 64 位十六进制的 SHA-256 核对它，并且不含其他 `curl` 或 `wget` 命令；检查 Mathlib 按一个 40 位十六进制的提交固定、工具链按名称固定；并检查测试工作流中没有 Lean 步骤。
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
  - `arrivals/stage1_sequences.json`：冻结的到达清单，4 个序列，每个序列 30 次到达（除 4 道开发集题之外的每道题）；
  - `lean_toolchain.example.json`：阶段 `pinned_lean` 的工具链记录模板，其中是占位符。
- `fixtures/`：见 [fixtures/README.md](fixtures/README.md)。
  - `catalog.json` 和 `actions.json`：题目目录和固定的基础动作菜单；
  - `tasks/<split>/<task_id>/Challenge.lean`、`hidden/<task_id>/Solution.lean` 和 `sim/<task_id>.json`：34 道题（训练集 11，开发集 4，保留集 6，`diag_same_source` 13）的可见命题、隐藏的参考证明和隐藏的目标图；
  - `lean/`：`RsiLean/Common.lean`，以及 `lakefile.lean` 和 `lean-toolchain`，后两者中以 `<pinned>` 标记代替固定值；
  - `expected/contrast_fixtures.json`：流程对照（模拟，状态为 `gap`）；`expected/same_source_registry.json`：手工维护的同源登记表，污染检查会读取它；以及一个 `.gitkeep`；
  - `_gen/generate.py`：`fixtures/` 中除 `README.md` 和 `expected/` 以外所有文件的生成器。
- `examples/`：`make_artifacts.py`，以及它写到 `artifacts/` 中供 `verify` 使用的五个产物。
- `tests/`：
  - 各模块的测试：`test_schema.py`、`test_manifest.py`、`test_events.py`、`test_theorem.py`、`test_verifier.py`、`test_fixture_data.py`、`test_resource.py`、`test_replay.py`、`test_replay_timeouts.py`、`test_proposer.py`、`test_router.py`；
  - `test_acceptance.py`：T01–T18、契约中的五项验收检查，以及在真实夹具运行上的检查（答案复用、结果标签、对比夹具、紧预算配置、汇总、重放，以及去掉 `diag_same_source` 到达后的重跑）；
  - `test_cli.py`、`test_cli_messages.py` 和 `test_boundaries.py`；
  - `test_lean_fixture_check.py`（Lean 工作流的辅助脚本，在一个合成的 Lake 项目上测试）和 `test_workflows.py`（两个工作流文件）；
  - 共用的合成辅助文件：`replay_fakes.py`、`d_fakes.py` 和 `__init__.py`。
- `docs/architecture.md`：需求到代码的对照表，列出各项设计选择及其理由，以及每一项未实现的内容（英文）。
- `docs/experiment_contract.json`：实验契约（阶段、事件类型和排序规则、清单键、必需指标、各臂、主对比、禁止性结论和初始验收检查）。
- `.github/workflows/tests.yml`：测试工作流，触发器为 `push`、`pull_request` 和 `workflow_dispatch`。它运行测试套件，并在已提交的夹具上运行五个入口，逐字节比较各次重复的记录文件，并检查生成器能复现已提交的文件。它既不安装也不启动 Lean。
- `.github/workflows/lean.yml` 和 `.github/scripts/lean_fixture_check.py`：Lean 工作流及其辅助脚本（见「Lean 检查」）。

## 问题

请提交 GitHub issue。

## 许可证

MIT，见 [LICENSE](LICENSE)。版权人以集体名义署为 "The rsi-lean authors"。
