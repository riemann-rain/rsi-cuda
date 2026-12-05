# rsi-lean

[English](README.md)

本仓库以测量 GPU 执行的那个阶段命名（即下文阶段表中的 `physical_factorial`）；程序包和项目的名称是 `rsi-lean`，阶段表列出了哪些阶段已经实现。

一个离线实验框架，用 Python 编写。核心部分只依赖标准库；物理层的一个可选后端（实时层的冻结打分器也用它）需要第三方库（见「物理层」）。按机械动作说，它做以下几件事：

- 冻结运行清单（manifest）：输入摘要、环境指纹、随机种子、预算、动作菜单和规则摘要。阶段 1 的运行不使用语言模型，所以没有采样参数。
- 写只追加的 JSONL 日志，事件有稳定 ID，并做去重。
- 在确定性假时钟（fake clock）下，让四个选择臂（A0–A3）处理小型 Lean 4 夹具题。题目目录共有 34 道题；其中 30 道在 4 个序列的每一个中都到达，其余 4 道是开发集题，从不到达：它们由宏准入门使用。
- 模拟器产生的每个证明产物都交给独立核验器检查。
- 离线重放日志，并检查十二条不变量。
- 跨臂写出配对汇总。
- 另有一个独立的工作流，用固定版本的 Lean 4 工具链和固定提交的 Mathlib 检查夹具的参考证明，并把同样的检查文件送给实时层的常驻检查器，它的判定必须与新起的 Lean 进程的判定一致。这项检查只覆盖参考证明：各臂的任何结果都不来自它。
- 一个物理命令在三种执行布局下重放同一份冻结的打分负载，该负载来自一条模拟逻辑轨迹。它检查各布局的逻辑输出是否逐位相同，并对照同布局对照比较物理成本。玩具后端给出模拟成本；可选的 torch 后端用一个本地固定的模型打分，给出在一台机器上测得的物理成本。
- 一个实时命令在真实截止期下运行臂 A0、A1 和 A2：一个冻结的本地模型在每个决策点给固定菜单的选项排序，两个长驻的 Lean 进程检查每个通过词法层的已提交方案，并复查每个被接受的方案。在任何实时块之前，一个预备阶段用 Lean 检查可见菜单所允许的每个检查文件（以陷阱结尾的方案被词法层拒绝，没有检查文件），对每个决策点打分两次，校准一个时间单位，并根据这些表预测每个臂的结果；随后把实时结果与预测比较。它的数字是在一台机器上测得的，或根据在那里测得的表预测出来的，其中没有一个属于本仓库。

各臂只在一个因素上不同：

| 臂 | 改变的内容 |
|---|---|
| A0 | 题与题之间重置状态 |
| A1 | 固定规则，读取同样的可见历史和实时预算（距该题宽限截止点的剩余时间） |
| A2 | 在固定动作菜单上在线更新 |
| A3 | A2 的选择器，另加宏；宏只有经独立核验后才准入 |

实时命令运行 A0、A1 和 A2 的新版本（见「实时层」）；它不运行 A3。

## 状态：阶段 `fixture_fake_clock`、`pinned_lean`、`physical_factorial` 和 `fixed_library_online`

- 阶段 `fixture_fake_clock` 已实现。各臂的所有结果都来自假时钟模拟器和夹具真值。无论出现在哪里，都标为模拟：
  - 证据标签为 `sim_attempt`、`sim_check`、`sim_recheck`；
  - 证书带 `"simulated": true`；
  - 每份汇总的第一行是 `SIMULATED` 横幅。
- 阶段 `pinned_lean` 只针对夹具的参考证明实现。Lean 工作流 `.github/workflows/lean.yml` 编译全部 34 个隐藏的参考文件，所用的是固定版本的 Lean 4 工具链和固定提交的 Mathlib。它还把某个臂能复现的 28 个参考证明以及 `native_decide` 陷阱送入固定版本 Lean 核验器（`rsi/verifier.py` 中的 `LeanVerifier`；标签为 `lean_kernel` 和 `lean_recheck`）。任何一个参考证明在这两项检查的任意一项中失败，工作流就失败。随后，工作流把同样的用例分两轮送给阶段 `fixed_library_online` 的常驻检查器，只要与新起进程的判定有任何不同就失败。工作流某次运行的结果见仓库的 Actions 页面；本仓库的文件不陈述任何一次运行的结果。见下文「Lean 检查」。
- `run-arm` 的各臂不使用 Lean。它们的运行使用阶段 1 核验器和假时钟，所以每个结果数字仍然是模拟的，Lean 检查对其中任何一个都不说明什么。
- 阶段 `physical_factorial` 已有前半部分：物理命令（`python -m rsi physical`），带玩具后端和 torch 后端，三种布局 `recompute`、`on_demand`（B0）和 `prefetch_deps`（B1），一致性规则，同布局对照和两种模式。玩具路径由测试工作流每个平台上的测试覆盖。没有任何工作流运行 torch 路径：它的测试只在装有可选库、有设备且有模型固定文件的环境中运行，仓库中不含任何设备结果。把布局与逻辑臂交叉的后半部分没有实现。见「物理层」。
- 阶段 `fixed_library_online` 已实现为命令 `python -m rsi live`：预备阶段（每个检查文件的判定表及门槛 G1、打分表及门槛 G2、校准和预测），在真实时钟上用冻结打分器和两个常驻 Lean 检查器运行的 A0、A1 和 A2 的实时块，对每个块对照判定表的审计，块的重放，以及对完整日程的汇总。测试套件用替身和模拟时间覆盖全部这些部分；其中启动真实 Lean 或真实设备的本地测试，在没有提供记录、模型固定文件和设备时被跳过。Lean 工作流在托管的运行器上运行常驻检查器（见上）。没有任何工作流运行打分器、预备阶段或实时块，实时运行的任何数字都不属于本仓库。没有实现的部分：设备内存守卫、哨兵检查、检查器内部的漂移标志、普查记录，以及汇总的若干部分（见「已知缺口」）。见「实时层」。

已知缺口（完整列表见 [docs/architecture.md](docs/architecture.md) 第 13、14、16 节）：

- `run-arm` 的结果是模拟的。`run-arm` 下 A0–A3 的每个计数、比率、对比、区间和成本都来自假时钟和阶段 1 核验器（标签 `sim_check`）。`run-arm` 的臂都不在 Lean 下运行：阶段 1 的配置加载器只接受阶段 `fixture_fake_clock`，而 `LeanVerifier` 拒绝宏步骤，所以 A3 的宏也没有一个经过 Lean 检查。实时命令在 Lean 下运行 A0–A2，不运行 A3。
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
- `LeanVerifier` 和常驻检查器所设限制在 POSIX 上的行为，只有 Lean 工作流会用真正的 Lean 实际用到。在 POSIX 上，这些限制是 rlimit，在 Lean 启动之前于子进程中设置。测试套件检查它们的取值，并在 POSIX 上检查这些限制名是否存在。没有工具链记录时，它不启动任何 Lean 进程；在 Linux 和 Windows 上，有 4 个测试用 Lean 的替身（运行一小段脚本、按检查器的行协议应答的 Python 解释器）在检查器的限制下启动常驻检查器自己的进程代码。因此只有在 Lean 工作流中（Linux 上）才有 Lean 进程在这些限制下运行。没有任何工作流在 macOS 上启动 Lean，也没有任何工作流在 Windows 上启动 Lean；在 Windows 上，这些限制由作业对象施加。
- Lean 工作流并没有固定它下载的所有内容。安装脚本按提交和 SHA-256 固定，工具链按名称固定，Mathlib 按提交固定；但该脚本下载的是运行时最新的 elan 发行版，工具链压缩包和 Mathlib 的构建缓存也都没有与摘要比对。工作流报告中的工具链记录说明一次运行实际用了什么。
- 本仓库的文件不陈述任何一次工作流运行的结果。测试工作流和 Lean 工作流在某个提交上的结果，见仓库的 Actions 页面。
- 物理层只实现了前半部分。后半部分加入：布局与逻辑臂 A2 和 A3 的交叉，根据测得的延迟评估截止期和交付，由模型的选择驱动路由器的闭环，环路中的 Lean，改变形状的布局，以及内核级忙碌时间和能耗。仓库中没有提交任何测量值。前半部分无法显示布局对交付或结果的影响、能力的任何变化，或超出一台机器、一个模型和一条轨迹仍然成立的成本；使用 `--smoke` 时，它从不覆盖 `library_change` 处的预取。
- 实时层没有设备内存守卫（配置键 `guards.device_headroom_bytes` 不被任何代码读取），没有哨兵检查（`sentinels.json` 写入的是空列表），没有来自检查器内部的漂移标志，也没有普查记录（`census.json` 只含块的状态和标志：守卫读取的计数不写入，块开始和结束时也不记录 CPU 或 GPU 时钟）。
- 实时汇总按臂和划分报告到达数、按时交付数，以及（只在 `summary.json` 中）每种结果的计数；按对比报告已确认、队列造成、由时序决定和预测失败的键；A/A 底线；固定历史诊断；以及学习者标志。它不报告簇自助法区间、各臂的资源向量、c_t - a_t 的分布、每小时的按时交付数、交付曲线、与打分表和判定表一致的计数、逐键的实时结果与预测的对照、必需指标表或 A2 逐决策的计数；`decisions.jsonl` 也不记录 A2 每个选项的 (alpha, beta)。它的两条措辞行提到了序列区间和交付曲线，而这两者它都不输出；它的「不主张」列表也不重复实验契约中的四条禁止性结论。
- 在这些夹具上，臂与臂之间的任何差异大体上都能从表中预测：臂能提交的每个检查文件都在预备阶段检查过，打分器的排序都在打分表中，而预测就是在这两张表上运行同一个核心。汇总说明：实时运行增加的是时序、队列和资源，不是新的判定；打分器的选择是它冻结的顺序；A2 - A1 的任何差异都是对失败历史的利用；它还把每个实时差异对照预测加以分类。
- 没有任何保留集题族有宏路径（见上面关于迁移探针的一条），所以这些夹具承载不了阶段 `verified_library_growth`：它在保留集上的主对比 A3 - A2 记录不到任何宏使用。必须先扩充夹具，加入保留集上的宏路径。
- 常驻检查器执行的是会话记录中的单请求限制（`request_timeout_ns`、`request_cpu_ns`）。预算规则还推导出一个墙钟兜底 max(`verification.backstop.floor_ns`, 10u) 和 4 倍兜底的 CPU 上限；每个块的清单都在 `resource_budget` 下记录这两个值，但没有任何代码把它们与会话记录比较。已提交的示例记录取的是下限及其 4 倍。
- 在既没有 `/proc` 也没有 Windows 调用的平台上（macOS），主机守卫数不到任何 Lean 进程，也读不到空闲内存，所以它让每个块都启动，常驻检查器的单请求 CPU 上限也不检查；墙钟兜底和回复上限仍然有效。
- `live` 接受任何运行根目录，包括仓库内的目录；物理命令会拒绝仓库内不在 `runs/` 之下的运行根目录。请使用 `runs/`（git 忽略）或仓库之外的目录。
- `live table` 不能续跑，也不探测并行度：中断的判定表从头开始，`--parallel` 照给定的值使用。即使某个校准块被标记、不完整或崩溃，`live calibrate` 也照样写出校准（除非这些校准块没有产生任何打分器样本或任何检查器样本），然后以退出码 1 结束。

## 环境要求

Python 3.10 或更高版本。核心部分、每个阶段 1 命令以及物理命令的玩具后端都无需安装任何东西，本软件包也不会下载任何东西。只有三条路径需要更多：Lean 检查需要 elan、固定版本的 Lean 工具链，以及 Mathlib 及其构建缓存，这些都由 Lean 工作流下载（见「Lean 检查」）；`physical run --backend torch` 需要可选依赖组 `torch` 中的库和一个本地模型目录（见「安装可选库」）；实时命令两者都需要：`live table`、`live calibrate` 和 `live run` 启动 Lean，需要一份工具链记录和一份会话记录；`live wtable`、`live calibrate` 和 `live run` 启动打分器，需要可选依赖组 `torch`、一个模型固定文件和一台设备（见「实时层」）。`live predict`、`live audit` 和 `live summarize` 两者都不需要。所有命令都在仓库根目录运行。

测试工作流 `.github/workflows/tests.yml` 在 Linux、macOS 和 Windows 上运行 CPython 3.12，并在 Linux 上运行 CPython 3.10。Lean 工作流在 Linux 上运行。没有任何工作流运行实时命令。

`-X utf8` 让各平台的文件读写都用 UTF-8。`-B` 避免在仓库中生成 `__pycache__`。

## 快速开始

时间一列给出单次运行墙钟时间的数量级；它随机器和 Python 版本而变。

| # | 命令 | 时间（数量级；随机器而变） | 作用 |
|---|---|---|---|
| 1 | `python -X utf8 -B -m unittest discover -s tests -t .` | 数分钟 | 898 个测试，输出 `OK (skipped=28)`。跳过的是实时 Lean 测试（它需要一份工具链记录，见「工具链记录」）、一个平台相关的进程限制测试（Windows 上跳过 POSIX rlimit 测试，其他平台跳过 Windows 作业对象测试）、可选的拒用词表检查（只有设置了 `RSI_LEAN_DENY_FILE` 才运行，见「安全」）、torch 后端的 18 个测试（它们需要可选库，其中一些还需要 `RSI_PHYSICAL_DEVICE_TESTS=1`、一台设备和一个模型固定文件，见「torch 后端的测试」），以及 `tests/test_live_local.py` 中实时层的 7 个本地测试：其中 6 个需要 `RSI_LEAN_TOOLCHAIN_FILE` 和 `RSI_LEAN_SESSION_FILE`，1 个需要 `RSI_PHYSICAL_DEVICE_TESTS=1`、`RSI_PHYSICAL_MODEL_CONFIG`、可选库和一台设备（见「实时层」）。账户无法创建符号链接时，模型固定文件的一个测试也被跳过，测试套件输出 `OK (skipped=29)`。在 macOS 上，用 Lean 的替身启动常驻检查器进程代码的 4 个测试也被跳过，测试套件输出 `OK (skipped=32)`。有可用的工具链记录时，实时 Lean 测试会启动两个 Lean 进程，测试套件少跳过一个；再有一份会话记录时，6 个本地 Lean 测试同时最多启动两个常驻检查器，并为一个方案启动两个新起的 Lean 进程，测试套件少跳过 7 个。 |
| 2 | `python -X utf8 -B -m rsi run-arm --config configs/stage1.json --arm all --seed-set fixed --repeat 2` | 数秒 | 8 次运行：A0–A3 各重复两次。对每个臂比较第 0 次与第 1 次重复的记录哈希。 |
| 3 | `python -X utf8 -B -m rsi run-arm --config configs/stage1.json --arm all --seed-set alt --repeat 2` | 数秒 | 同上，换用第二套种子。 |
| 4 | `python -X utf8 -B -m rsi replay runs/A3-fixed-77365ff40b4f-r0` | 不到一秒 | 从日志重建这次运行，检查不变量 I1–I12，并重算哈希。 |
| 5 | `python -X utf8 -B -m rsi validate-manifest runs/A3-fixed-77365ff40b4f-r0/manifest.json` | 不到一秒 | 根据磁盘上的文件重算清单中的每个摘要。 |
| 6 | `python -X utf8 -B -m rsi summarize runs/A0-fixed-77365ff40b4f-r0 runs/A1-fixed-77365ff40b4f-r0 runs/A2-fixed-77365ff40b4f-r0 runs/A3-fixed-77365ff40b4f-r0 --out runs/summary-fixed` | 不到一秒 | 写出 `summary.json` 和 `summary.md`。 |
| 7 | `python -X utf8 -B -m rsi summarize runs/A0-alt-77365ff40b4f-r0 runs/A1-alt-77365ff40b4f-r0 runs/A2-alt-77365ff40b4f-r0 runs/A3-alt-77365ff40b4f-r0 --out runs/summary-alt` | 不到一秒 | 同上，针对种子集 `alt` 的运行。 |
| 8 | `python -X utf8 -B -m rsi verify --task tr_ring_01 --artifact examples/artifacts/accept_tr_ring_01.json` | 不到一秒 | 用阶段 1 核验器检查一个产物。退出码 0（接受）。 |
| 9 | `python -X utf8 -B -m rsi verify --task tr_frob_01 --artifact examples/artifacts/t12b_native_decide_tr_frob_01.json` | 不到一秒 | 退出码 1：拒绝，理由 `forbidden_axiom`。 |
| 10 | `python -X utf8 -B -m rsi verify --task tr_ring_01 --artifact examples/artifacts/accept_tr_ring_01.json --verifier lean` | 不到一秒 | 没有工具链记录时：退出码 3，`toolchain_missing`，不启动任何进程。当 `RSI_LEAN_TOOLCHAIN_FILE` 指向一份可用的记录时，该命令启动两个 Lean 进程（每个都要导入 Mathlib），并以退出码 0 结束，标签为 `lean_kernel` 和 `lean_recheck`，且 `"simulated": false`（见「工具链记录」）。 |
| 11 | `python -X utf8 -B -m rsi run-arm --config configs/stage1.json --arm A3 --repeat 2 --runs-root runs/crash-demo --crash-after validation_finished:3` | 数秒 | 第 0 次重复在第三个 `validation_finished` 事件后崩溃，随后恢复，再与第 1 次重复比较。恢复后的运行的 `host.json` 状态为 `resumed`。 |
| 12 | `python -X utf8 -B -m rsi run-arm --config configs/stage1_tight.json --arm all --seed-set fixed --repeat 2 --runs-root runs/tight` | 数秒 | 紧预算配置（见下面的说明）：8 次运行，按第 2 行的方式比较各次重复。 |
| 13 | `python -X utf8 -B -m rsi summarize runs/tight/A0-fixed-de58d2278d4f-r0 runs/tight/A1-fixed-de58d2278d4f-r0 runs/tight/A2-fixed-de58d2278d4f-r0 runs/tight/A3-fixed-de58d2278d4f-r0 --out runs/summary-tight` | 不到一秒 | 写出紧预算运行的汇总。 |
| 14 | `python -X utf8 -B -m rsi physical run --config configs/physical.json --backend toy --session 0` | | 物理命令在玩具后端上的一个会话（模拟，假时钟；没有模型，没有设备）。以退出码 0 结束，一致性标签为 `physical`；写出 `runs/physical/bde490a9fe06-s0`。 |
| 15 | `python -X utf8 -B -m rsi physical run --config configs/physical.json --backend toy --session 1` | | 第二个会话；它的 `config.json`、`schedule.json`、负载与记号文件、`chunks.jsonl`、`blocks.jsonl`、`summary.json`、`summary.md` 以及每个单元的 `manifest.json`、`choices.jsonl` 和 `hashes.json` 与会话 0 逐字节相同（`session.json` 和 `host.json` 不同）。 |
| 16 | `python -X utf8 -B -m rsi physical compare runs/physical/bde490a9fe06-s0 runs/physical/bde490a9fe06-s1` | | 重新推导两份汇总，并逐个列出各会话。退出码 0。 |
| 17 | `python -X utf8 -B -m rsi physical run --config configs/physical.json --backend torch --session 2` | | 没有模型固定文件时：退出码 3，`model_config_missing`，不写出会话目录。 |

关于这些命令：

- 运行目录名为 `<arm>-<seed set>-<config digest>-r<repeat>`（臂、种子集、配置摘要、重复序号）。`77365ff40b4f` 是 `configs/stage1.json` 的摘要，`de58d2278d4f` 是 `configs/stage1_tight.json` 的摘要。文件解析后的内容改动时，对应摘要会变。`run-arm` 会打印准确的目录名。
- `configs/stage1_tight.json` 是 `configs/stage1.json` 改了两处预算的版本：迟到宽限从 200 毫秒改为 10 毫秒；另加一条取消策略，在到达后 91 毫秒触发，即宽限截止点（80 毫秒截止期加 10 毫秒宽限）之后 1 毫秒。到宽限截止点仍在运行的尝试以 `timed_out` 结束，到 91 毫秒仍在等待核验结论的尝试以 `cancelled` 结束，所以两种结果都会在真实夹具上出现。A1–A3 在到达时看到的实时预算是 90 毫秒，而不是 280 毫秒。在固定种子的运行中，`cancelled` 只出现在 `diag_same_source` 题上。
- `bde490a9fe06` 是一个玩具会话的有效配置摘要的前 12 个十六进制字符：已提交的 `configs/physical.json`、玩具模型记录、后端类型和设备类别。其中任何一项改变时它都会变。
- 运行输出写入 `runs/`，git 忽略这个目录。上面的命令可以重新生成它，所以不经 git 复制这个文件夹时请把它排除在外（`git archive` 会排除它）。
- 用阶段 1 核验器检查时，`examples/artifacts/` 中的其余示例产物给出下列拒绝，退出码都是 1：
  - `wrong_goal_tr_affine_01.json`：`wrong_goal`；
  - `missing_proof_tr_ring_01.json`：`missing_proof`；
  - `env_changed_tr_affine_01.json`：`env_mismatch`。

  按文件名使用 `--task tr_affine_01` 或 `--task tr_ring_01`。
- 重新生成示例产物：`python -X utf8 -B examples/make_artifacts.py`。重新生成夹具：`python -X utf8 -B fixtures/_gen/generate.py --out fixtures`。两者都与已提交文件逐字节一致。

## 七个入口（`python -m rsi`）

| 命令 | 参数 | 退出码 |
|---|---|---|
| `validate-manifest` | `<manifest.json> [--config FILE]` | 0 有效；1 列出问题 |
| `verify` | `--task ID --artifact FILE [--verifier sim\|lean] [--config FILE] [--seed-set fixed\|alt] [--attempt-no N] [--snapshot RUN_DIR --seq SEQ_ID [--at NS]]` | 0 接受；1 拒绝或 infra_error，或配置文件无法读取或无效；2 产物无法读取、未知的 `--seed-set`（sim 核验器），或 `--snapshot` 运行目录没有 `library.jsonl` 或其中没有 `--seq` 所指序列的任何库记录；3 使用 `--verifier lean` 而没有可用的工具链记录（见「工具链记录」） |
| `replay` | `<run_dir>` | 0 不变量成立且哈希一致；否则 1 |
| `run-arm` | `--config FILE --arm A0\|A1\|A2\|A3\|all [--seed-set fixed\|alt] [--repeat N] [--runs-root DIR] [--crash-after TYPE:N] [--layout on_demand\|prefetch_deps]` | 0 运行已写出且各次重复一致；1 不一致（打印第一条不同的记录），或配置文件无法读取或无效；3 保留臂（A4、B0、B1、M0、M1） |
| `summarize` | `<run_dir>... --out DIR` | 0 汇总已写出；1 拒绝：同一臂有两次运行、保留臂，或清单在因子字段（臂、运行 ID）之外有差异 |
| `physical` | `pin`、`run` 或 `compare`，选项见「物理层」下的「命令」 | `pin`：0 已写出；1 模型目录被拒绝。`run`：0 完整且标签为 `physical`；1 逻辑差异、会话不完整或配置无效；3 没有测量任何东西。`compare`：0 已确认；1 有问题。三者的 2 都是用法错误 |
| `live` | `table`、`wtable`、`calibrate`、`predict`、`run`、`audit` 或 `summarize`，选项见「实时层」下的「命令」 | 0 完成且门槛通过；1 门槛未通过、有块被标记或有检查不一致，或缺少预备阶段的文件；2 用法错误；3 Lean、会话记录、打分器、某个守卫或环境不可用，或请求了保留臂，被拒绝的那一步什么都不启动（各子命令的细节见「实时层」） |

B0 和 B1 是 `physical` 命令的布局标签，不是 `run-arm --arm` 的取值。`replay`、`validate-manifest` 和 `summarize` 对物理命令的目录给出指向 `physical compare` 的提示，并以退出码 2 结束。`run-arm` 对阶段 `fixed_library_online` 的配置，以及 `validate-manifest` 和 `summarize` 对该阶段的清单，都给出指向 `python -m rsi live` 的提示，并以退出码 2 结束；`replay` 则重放一个实时块（见「实时层」）。

另有全局选项 `--repo-root DIR`（默认为当前目录）。退出码 2 表示用法错误。正常输出中的路径都相对于仓库根目录。错误信息从不给出仓库内文件的绝对路径。读取配置、运行清单、到达清单、题目目录或动作菜单时出错，错误信息用文件的基本名指称该文件，`--snapshot` 和 `summarize` 关于运行目录的错误也是如此；其他信息给出相对于仓库根目录的路径（仓库之外的路径给出基本名，`--artifact` 则照给定的写法给出）。遇到操作系统错误时，错误信息只给出操作系统给出的原因，不给出它的完整消息，因为其中含有绝对路径。

每个运行目录包含：

- `manifest.json`；
- `events.jsonl`、`decisions.jsonl`、`attempts.jsonl`、`feedback.jsonl`、`certificates.jsonl`、`artifacts.jsonl`、`library.jsonl`；
- `hashes.json`：`events`、`decisions`、`attempts`、`feedback`、`certificates`、`library` 的记录哈希，不含主机元数据；
- `config.json`：配置的冻结副本；
- `simulation.json`：资源合计和缓存统计；
- `host.json`：解释器名称和版本、操作系统名称和机器架构（不含主机名、用户名或路径）、墙钟开始和结束时间、实际耗时、重复序号、种子集、布局和状态（`complete`、`crashed` 或 `resumed`），不进入任何哈希。

## 阶段

阶段名称取自实验契约 [docs/experiment_contract.json](docs/experiment_contract.json)。阶段 `fixture_fake_clock` 和 `fixed_library_online` 已实现，`pinned_lean` 只针对夹具的参考证明实现，`physical_factorial` 实现了前半部分，其余阶段是扩展点。

| 阶段 | 在本仓库中的状态 |
|---|---|
| `fixture_fake_clock` | 已实现。所有结果都是模拟的。 |
| `pinned_lean` | 只针对夹具的参考证明实现。Lean 工作流在固定版本的工具链下编译全部 34 个隐藏的参考文件，并把某个臂能复现的 28 个参考证明以及 `native_decide` 陷阱送入 `LeanVerifier`；提供工具链记录时，`verify --verifier lean` 可以检查单个产物。`run-arm` 的臂都不在 Lean 下运行：`configs/stage1.json` 和 `configs/stage1_tight.json` 保持 `lean.enabled: false`，阶段 1 的配置加载器拒绝这个阶段，`LeanVerifier` 也拒绝宏步骤。所以 `run-arm` 的每个结果数字仍然是模拟的。 |
| `fixed_library_online` | 已实现为 `python -m rsi live`：预备阶段（判定表及门槛 G1、打分表及门槛 G2、校准、预测），用冻结打分器和两个常驻 Lean 检查器在真实截止期下运行的 A0、A1 和 A2 的实时块，审计、重放和汇总。它的数字是在一台机器上测得的，或根据测得的表预测出来的，没有一个被提交。没有实现：设备内存守卫、哨兵检查、检查器内部的漂移标志、普查记录以及汇总的若干部分。A3 和 A4 的退出码为 3。见「实时层」。 |
| `verified_library_growth` | 未在真实核验下实现。A3 只在假时钟下存在，`live run --arms A3` 的退出码为 3。这些夹具承载不了这个阶段：没有任何保留集题族有宏路径。 |
| `physical_factorial` | 已实现前半部分：`physical run` 在布局 `recompute`、`on_demand`（标签 B0）和 `prefetch_deps`（标签 B1）下执行同一份冻结的打分负载，检查逐位一致，并对照同布局对照为每个对比分类，可用玩具后端（模拟）或 torch 后端（在一台机器上测量）。不运行：布局与逻辑臂的交叉、某种布局下的截止期和交付、闭环，以及环路中的 Lean。B0 和 B1 不是 `run-arm --arm` 的取值（退出码 3）。 |
| `meta_rule_comparison` | 未实现。M0/M1 为保留臂。 |

A4 臂（屏蔽宏的使用，或冻结选择）以及在线保留集反馈层也是扩展点。A4 臂和保留集反馈层会抛出 `NotImplementedError`，命令行对它们返回退出码 3。物理层不是配置阶段：`configs/stage1.json` 和每个阶段 1 命令都保持阶段 `fixture_fake_clock`，`configs/physical.json` 只由物理命令读取。`configs/stage3.json` 是阶段 `fixed_library_online` 的配置；实时命令和 Lean 工作流中的常驻检查器步骤读取它。`run-arm` 拒绝它，并给出指向 `python -m rsi live` 的提示（退出码 2）；`verify --config` 和 `validate-manifest --config` 把它当作无效配置拒绝（退出码 1）。

## Lean 检查（阶段 `pinned_lean`）

Lean 工作流 `.github/workflows/lean.yml` 用 Lean 4 工具链检查夹具的参考证明，并把同样的检查文件送给实时层的常驻检查器。它在手动触发时运行，也在每次改动了 `fixtures/`、`rsi/`、`.github/scripts/`、`configs/stage3.json`、`configs/lean_session.example.json` 或该工作流文件的推送时运行。它只有一个作业 `lean`，在 `ubuntu-latest` 上运行，时间上限为 240 分钟：

1. 用安装脚本 `elan-init.sh` 安装 elan，不设默认工具链。该脚本在一个固定的提交处取得，并在运行之前用 `sha256sum -c` 与固定的哈希比对。
2. 在检出目录之外写出一个 Lake 项目（`.github/scripts/lean_fixture_check.py prepare`）：它是 `fixtures/lean/` 的副本，其中的 `<pinned>` 标记（在 lakefile 和 `lean-toolchain` 中）已被填入。已提交的文件从不被改动。
3. 在该项目中运行 `lake update`、`lake exe cache get` 和 `lake build RsiLean`。elan 下载固定版本的工具链，Lake 取得固定提交处的 Mathlib 及其依赖，以及 Mathlib 的构建缓存，并构建共享模块 `RsiLean.Common`。
4. 核验器检查（`lean_fixture_check.py check`）。对于参考证明能被某个臂复现的每道题，其参考路径由固定动作菜单渲染出来，并送入 `LeanVerifier`：共 28 个参考证明。每一个都必须被两个各自独立的 Lean 进程接受，合计 56 次 Lean 编译。`native_decide` 陷阱（属于 `tr_frob_01`）也被送入，并且必须被拒绝；词法层在任何进程启动之前就拒绝它。这样共有 29 个用例。其余 6 个参考证明连同各自的原因码列在 `not_sent` 下：`ho_norm_01..02` 和 `ho_orbit_01..02`（`binder_cannot_resolve`），以及 `diag_frob_units_01..02`（`outside_base_menu`）。这一步还把工具链记录写到运行器的临时目录中，既在检出目录之外，也在报告目录之外。
5. 直接编译。每个 `fixtures/hidden/<task_id>/Solution.lean`（共 34 个）都原样用 `lake env lean` 编译，每次两个文件。只有当 Lean 以状态 0 退出且不输出任何内容时，文件才算通过，所以警告和错误一样会使这一步失败。能覆盖那 6 个参考证明（`not_sent` 列表中的那些）的只有这一步。第 4 步失败之后，这一步仍会运行。
6. 常驻检查器（`lean_fixture_check.py session`）。第 4 步的 29 个用例改盖会话环境指纹后，分两轮送给阶段 `fixed_library_online` 的常驻检查器 `LeanSessionChecker`（见「实时层」）：先是一个新进程按题目顺序检查，然后是另一个新进程按用 `configs/stage3.json` 的日程种子打乱的顺序检查。检查器只接受 `configs/stage3.json` 的语法所枚举出的 284 个检查文件（哈希许可清单），其限制取自 `configs/lean_session.example.json`。对每个用例，两轮都必须给出与第 4 步的新起进程相同的判定、原因、检查文件的 SHA-256、接受时的公理，以及 Lean 消息行的 SHA-256（接受时要与两个新起进程都相同）；陷阱和第 4 步一样，在发送任何内容之前就被拒绝。出现差异、检查器没有就绪或因触及限制而重启、磁盘上的文件发生变化，都会使这一步失败。只要第 4 步运行过，这一步就运行，第 4 步或第 5 步失败之后也运行；没有第 4 步的报告或记录时，这一步失败。
7. 把报告目录作为产物 `lean-report` 上传，并检查检出目录没有变化。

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
- 在第 6 步中，某一轮常驻检查与预期不同的用例是一行带 `DIFFERS` 标记的输出，后面跟着不同的字段和常驻检查器的消息；最后一个用例之后，这一步以退出码 1 结束。对于没有就绪的检查器、每个被替换的检查器进程，以及含有 `infra_error` 用例的那一轮中的每个进程，辅助脚本会输出该进程写到 stderr 的最后部分；检查器没有就绪时，这一步在写出报告之后以退出码 1 结束。退出码 2 表示报告、工具链记录或会话记录缺失或不可用，或记录不是第 4 步的工具链；这时不发送任何内容。退出码 3 表示找不到 Lean 可执行文件。

这项检查不覆盖的内容：

- 任何臂的结果。工作流不运行任何臂：`run-arm` 的每个结果数字仍然是模拟的，那里也不运行任何实时块。
- 常驻检查器对 28 个参考证明和陷阱之外的方案的检查。`live table` 把全部 284 个检查文件都送给它，但只在有人运行这个命令的地方。
- 目标图的 `modeled` 边（声称某个 tactic 能关闭目标或会卡住），以及所有时长。
- 宏步骤。`LeanVerifier` 拒绝它们，所以 A3 的宏没有一个经过 Lean 检查。
- 那 6 个参考证明（`not_sent` 列表中的那些）的核验器路径：它们被直接编译，但不可能有带 `lean_kernel` 标签的证书。

`fixtures/catalog.json` 为每道题记录两项检查中哪些适用（字段 `lean_check`）：`verifier_and_direct` 用于 28 道题（第 4 步的那些），`direct_only` 用于另外 6 道题（只有第 5 步能覆盖它们）。这个值说的是机制，不记录任何一次运行的结果。`fixtures/` 下的每个 Lean 文件都以一行 `-- lean_check:` 开头：隐藏的参考文件带有所属题目的目录值，挑战文件带单词 `none`，`Common.lean` 和 lakefile 带单词 `lake_build`。见 [fixtures/README.md](fixtures/README.md) 的「Lean checks」一节。

### 手动运行检查

需要 `PATH` 上有 elan，`lake update` 和 `lake exe cache get` 需要联网，还需要数 GB 的磁盘空间：在这些固定版本下，库路径中的 `.olean` 文件合计约 4.5 GiB。在仓库根目录运行这些命令。`--out` 必须指向检出目录之外的一个新目录或空目录。`check` 命令是 56 次 Lean 编译，每次都要导入 Mathlib。只想检查少数用例时加上 `--only`。`session` 命令启动两个常驻检查器，每个只导入一次 Mathlib，然后逐个检查各用例。

Linux 和 macOS：

```
python -X utf8 -B .github/scripts/lean_fixture_check.py prepare --out ../lean-project --toolchain leanprover/lean4:v4.15.0 --mathlib-rev 9837ca9d65d9de6fad1ef4381750ca688774e608
(cd ../lean-project && lake update && lake exe cache get && lake build RsiLean)
python -X utf8 -B .github/scripts/lean_fixture_check.py check --project ../lean-project --lean "$(cd ../lean-project && elan which lean)" --report ../lean-report --timeout-s 300 --memory-bytes 17179869184 --write-toolchain ../lean-toolchain.json
python -X utf8 -B .github/scripts/lean_fixture_check.py session --report ../lean-report --toolchain-record ../lean-toolchain.json --session-record configs/lean_session.example.json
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
python -X utf8 -B .github/scripts/lean_fixture_check.py check --project ..\lean-project --lean $lean --report ..\lean-report --timeout-s 300 --memory-bytes 17179869184 --write-toolchain ..\lean-toolchain.json
python -X utf8 -B .github/scripts/lean_fixture_check.py session --report ..\lean-report --toolchain-record ..\lean-toolchain.json --session-record configs\lean_session.example.json
```

Lean 工作流在 Linux 上运行这些步骤。没有任何工作流在 macOS 或 Windows 上运行它们（见「已知缺口」）。

要像第 5 步对全部 34 个文件所做的那样直接编译单个隐藏文件，在项目目录中运行 `lake env lean <checkout>/fixtures/hidden/tr_ring_01/Solution.lean`，把 `<checkout>` 换成检出目录的路径。命令不输出任何内容并以状态 0 退出，就说明该文件通过编译。

辅助脚本自己不启动任何进程：Lean 由 `LeanVerifier` 和 `LeanSessionChecker` 启动，上面的 `lake` 和 `elan` 命令由你自己运行。它有三个子命令：

| 子命令 | 选项 | 退出码 |
|---|---|---|
| `prepare` | `--out DIR --toolchain NAME --mathlib-rev REV` | 0 项目已写出；2 拒绝：`--out` 位于检出目录之内，或不是新目录或空目录，或某个值不是工具链名称或修订名称 |
| `check` | `--project DIR --lean FILE --report DIR [--lean-path LIST] [--only TASK[,TASK...]] [--write-toolchain FILE] [--max-heartbeats N] [--timeout-s N] [--memory-bytes N] [--output-bytes N]` | 0 所选的每个用例都符合预期；1 有用例的结果与预期不同；2 用法或配置错误，不发送任何内容；3 Lean 可执行文件不可用 |
| `session` | `--report DIR --toolchain-record FILE --session-record FILE` | 0 两轮常驻检查在每个用例上都与新起进程一致；1 有用例不一致、检查器没有就绪或因触及限制而重启，或者两轮期间磁盘上的文件发生了变化；2 用法或配置错误（报告、工具链记录或会话记录缺失或不可用，记录不是报告所用的工具链，磁盘上的文件与记录不符，报告中没有本检出目录的用例），不发送任何内容；3 Lean 可执行文件不可用 |

`check` 的选项：

- `--lean FILE`：工具链自带的 `lean` 可执行文件，即在项目内运行 `elan which lean` 所输出的那个，而不是同名的 elan 代理。不带 `--lean-path` 时，代理会被拒绝，退出码为 2，因为工具链的库目录是在可执行文件旁边查找的。
- `--lean-path LIST`：可选。不带它时，库路径由项目推导：先是 `.lake/packages/<name>/.lake/build/lib`（`lake-manifest.json` 中的每个包各一项，按清单顺序），然后是 `.lake/build/lib`，最后是 `lib/lean`（位于 `bin` 目录旁边，即 `--lean` 所在的目录旁边）。带上它时，其值按平台的路径分隔符切开，每个相对条目都相对于 `--project` 解析，也就是 `lake env` 输出其条目时所相对的目录。在 Linux 和 macOS 上，`--lean-path "$(cd ../lean-project && lake env printenv LEAN_PATH)"` 按 Lake 的顺序传入同样的目录。无论哪种方式，每个条目都必须是已存在的目录。唯一的例外是清单中某个没有构建输出的包的构建目录：它被略去，并在报告的 `lean_path_not_built` 下列出。检查文件导入的每个模块，都必须在某个条目下有对应的 `.olean` 文件。条目的顺序是记录的一部分：同样的目录换一种顺序，会得到另一个 `.olean` 摘要和另一个环境指纹。
- `--only TASK[,TASK...]`：只保留所列题目的用例；陷阱是 `tr_frob_01` 的一个用例。未知的题目 ID 是用法错误。
- `--write-toolchain FILE`：同时写出工具链记录（见下一节）；`session` 读取它。
- `--timeout-s N`（默认 60）、`--memory-bytes N`（默认 4294967296）和 `--output-bytes N`（默认 1048576）是每个 Lean 进程的限制，`--max-heartbeats N`（默认 200000）是 Lean 的 `maxHeartbeats`。工作流传入 `--timeout-s 300 --memory-bytes 17179869184`：在 POSIX 上，内存限制约束的是地址空间，而 Lean 把它导入的 `.olean` 文件映射到地址空间中。

`check` 把 `lean_report.json` 写入报告目录：每个用例的判定、每个 Lean 进程消息行的 SHA-256、没有发送的题目、不含本地路径的工具链记录，以及每次 Lean 编译的墙钟时间。每个用例的检查文件保存在同一目录的 `work/` 下。对于结果与预期不同的用例，Lean 自己的输出只打印到终端。

`session` 把 `session_report.json` 写入同一目录：每个用例的两方结果、会话限制，以及每个检查器进程的就绪事实和关闭事实，不含路径。检查器没有启动时，这个文件照样写出：`complete` 为 false，`failed_start` 给出是哪一轮和原因，并包含已运行各轮的结果。每个检查器的工作目录只放它的脚本（检查文件经标准输入送达），保存在 `work/session-p1` 和 `work/session-p2` 下。只打印到终端的有：不一致用例的常驻检查器消息、每个就绪的检查器的一行就绪事实，以及上文所列情形下检查器进程 stderr 的最后部分。

### 工具链记录

`LeanVerifier` 和常驻检查器只在有工具链记录时才启动 Lean。记录包括：可执行文件的路径和 SHA-256、工具链名称、Mathlib 提交、`lake-manifest.json` 的哈希、库路径及其 `.olean` 摘要、`fixtures/lean/RsiLean/Common.lean` 的 SHA-256、Lean 的 `maxHeartbeats`，以及各项限制。`configs/lean_toolchain.example.json` 是模板，其中的占位符会被拒绝；`check --write-toolchain FILE` 写出一份填好的记录。记录中含有本地路径。请把它放在仓库目录树之外，或放在 `configs/<name>.local.json` 中（git 忽略这类文件）；在检出目录之内，`--write-toolchain` 不接受其他位置。

记录中的库路径必须全部是已存在目录的绝对路径。`LeanVerifier` 在一个全新的工作目录中启动 Lean，相对条目在那里指不到任何东西，所以对于含有相对条目或不存在的条目的记录，它在任何进程启动之前就拒绝：结果为 `infra_error`，原因为 `toolchain_missing`，详情形如 `lean_path_invalid: entry 2 of 3 is not an absolute path`。辅助脚本在构建记录之前，先把相对的 `--lean-path` 条目相对于 `--project` 解析。

环境变量 `RSI_LEAN_TOOLCHAIN_FILE` 指定磁盘上任意位置的一份记录（在 PowerShell 中：`$env:RSI_LEAN_TOOLCHAIN_FILE = '<file>'`）。有四处读取它：

- `python -m rsi verify --verifier lean`（快速开始的第 10 行）。这个变量是这条路径的开关：设置之后，记录从该文件读取，不再查看 `lean.enabled`。不设置时，读取的是配置中 `lean.toolchain_config` 所指的记录，并且 `lean.enabled` 必须为 true，而配置加载器对阶段 `fixture_fake_clock` 拒绝这一点；所以命令以退出码 3 结束。退出码 3 时输出一行 JSON，其中 `kernel_verdict` 为 `infra_error`，`reason_code` 为 `toolchain_missing`，`detail` 不含任何路径，另有一条说明：没有启动任何进程。记录不可用时结果相同：文件无法读取或被拒绝，可执行文件不存在或与记录的 SHA-256 不符，或库路径有上面所说的问题。
  - 带有该配置的模拟环境指纹的产物（除 `env_changed_tr_affine_01.json` 外的每个示例产物都是如此），按同样的步骤和文本、改盖 Lean 环境指纹后检查；stderr 上有一条说明指出这一点。带有其他指纹的产物按原样检查。
  - 在这条路径上，`accept_tr_ring_01.json` 是唯一能到达 Lean 的示例产物。其余的在任何进程启动之前就被拒绝，退出码都是 1：`t12b_native_decide_tr_frob_01.json` 的理由是 `forbidden_token`（阶段 1 核验器给出的是 `forbidden_axiom`），`wrong_goal_tr_affine_01.json` 是 `wrong_goal`，`missing_proof_tr_ring_01.json` 是 `missing_proof`，`env_changed_tr_affine_01.json` 是 `env_mismatch`。
  - 检查文件写在 `runs/verify/` 下。
- 实时 Lean 测试（`tests/test_verifier.py` 中的 `LeanVerifierLiveTests`）。它读取这个变量，否则读取 `configs/lean_toolchain.local.json`；两者都没有时跳过。它送入 `native_decide` 陷阱（必须在任何进程启动之前被拒绝）和 `tr_ring_01` 的参考证明（必须被两个 Lean 进程接受）。变量所指的记录必须可用：否则测试失败，失败信息给出原因，从不给出文件。`configs/lean_toolchain.local.json` 不可用时，测试被跳过，并给出原因。
- 实时命令 `live table`、`live calibrate` 和 `live run`。它们只读取这个变量，从不读取配置键，还需要 `RSI_LEAN_SESSION_FILE`；两者缺一、记录或会话记录被加载器拒绝，或可执行文件不存在或与记录不符时，它们以退出码 3 结束，什么都不启动（见「实时层」）。
- 实时层的本地 Lean 测试（`tests/test_live_local.py` 中的 `LeanSessionLocalTests`）。只有当两个变量都指向已存在的文件时它们才运行，否则被跳过。

## 模拟器给出的数字是什么

它们是模拟的夹具结果，不是研究成果。

- 时长由配置中的建模成本常数和 `fixtures/sim/` 下的目标图决定，由假时钟读出。
- 判定来自阶段 1 核验器，标签为 `sim_check`。这个核验器从夹具重建目标，忽略模拟器自己的声明，并用一个新实例复验。它仍然是模拟器，没有任何 Lean 进程参与。对参考证明的 Lean 检查并不改变这一点：运行目录或汇总中的任何数字都不来自 Lean。
- 阶段 1 的运行不涉及任何语言模型。因此各臂之间的任何差异都来自夹具成本常数和固定的路由规则，而不是任何模型能力。物理命令只在 torch 后端上用一个冻结的模型打分；它保持逻辑不变，不产生任何结果。实时命令把一个冻结的模型用作固定菜单的打分器，它的结果是测得的，不是模拟的（见「实时层」）。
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

## 物理层（阶段 `physical_factorial`，前半部分）

入口 `python -m rsi physical` 在若干种执行布局下运行同一份冻结的打分负载，并比较它们的物理成本。逻辑保持不变：不运行任何臂，不产生任何判定，这一层的任何数字都不说明推理能力。

### 问题与不主张的内容

在逻辑负载冻结（同样的请求、同样顺序的同样候选、同样的记号 ID）的前提下，一个会话在一台设备上回答两个问题：

- 在每种布局下，逻辑输出是否逐位相同（在设备上的测试 T08）？
- 各布局在物理成本上的差异是否超过该会话中同布局噪声？成本指总工作量、决策路径上的时间、相对于计划释放时刻的延迟、主机与设备之间搬运的字节数，以及峰值内存，各自单独报告，从不相加。

两种回答都是会话可以接受的结果，包括「一致性不成立」和「每个对比都落在同布局下限之内」。每份物理汇总都以「Not claimed」列表结尾：实验契约中的四条禁止性结论（其中一条是延迟的改善意味着推理能力的提高），模型或某个逻辑臂能力的任何变化，从到达到一个已核验证明的端到端成本（不运行核验器），在线同址比较（各布局在一台机器上先后运行），以及对某种设备的任何参考值。玩具后端的汇总还列出任何测得的成本。

### 负载

- `physical run` 重新生成 `configs/stage1.json`、臂 A3、种子集 `fixed` 的模拟逻辑轨迹（即 `configs/physical.json` 的 `logic` 块），重放它并核对其哈希。
- 每个菜单非空的路由决策是一个请求。它的候选是日志中菜单的选项，按日志顺序，由固定动作菜单渲染为文本。准入决策和菜单为空的决策被跳过并计数。
- 一个冻结的模型按平均记号对数概率为每个候选打分，所用提示模板为 `menu-score/0.1.0`（列出基础动作的前言、可见的库、题目命题），规则为 `mean_token_logprob/0.1.0`。模型只打分：它不生成文本，它的选择不引导轨迹，模型的任何输出都不到达 Lean。只要日志中的菜单含有陷阱动作，它就仍是候选，因为候选列表就是日志中的菜单。
- 文本在任何测量之前按段一次性切分为记号。每种布局收到同样的记号 ID；超过上限的负载被拒绝（`workload_ceiling`，退出码 3），从不截断。

### 布局与开关

两个开关决定依赖状态（前言的键值状态 `env`，以及可见库的键值状态 `lib`）如何处理：

| 开关 | 取值 | 含义 |
|---|---|---|
| `retain` | `none`、`sequence` | 每个请求之后丢弃依赖状态，或保留到块结束 |
| `prefetch` | `off`、`events` | 依赖计算只在决策路径上进行，或者还在事件 `sequence_start` 和 `library_change` 处于路径之外进行 |

| 布局 | `retain` | `prefetch` | 标签 |
|---|---|---|---|
| `recompute` | `none` | `off` | 无（诊断用） |
| `on_demand` | `sequence` | `off` | B0 |
| `prefetch_deps` | `sequence` | `events` | B1 |

- 三种布局在同样的形状上执行同样的计算：布局只决定依赖计算何时进行、其结果是否保留。这就是逐位一致被要求、而不只是被期望的原因。
- B0 和 B1 是物理命令中布局的标签。它们不是 `run-arm --arm` 的取值，该命令对它们返回退出码 3。布局名 `on_demand` 和 `prefetch_deps` 在设备上的含义，与 `run-arm --layout` 在假时钟上的含义相同。
- 对比，每个都是第二个单元减第一个单元：`reuse`（`recompute`，`on_demand`），`prefetch`（`on_demand`，`prefetch_deps`，即 B1 减 B0），`combined`（`recompute`，`prefetch_deps`），以及对照 `twin`（`on_demand`，`on_demand-twin`）。为以后的布局保留的取值（`retain: "task"`、其他预取触发点、`candidate_mode: "batch"`）以退出码 3 拒绝。

### 一致性规则

- 第 1 级，输入：每个单元都给出同样的文本摘要、记号摘要、模型记录、软件栈摘要和环境指纹。
- 第 2 级，遍间不变：一个单元内同一序列的每一遍都给出同样的逻辑记录，包括每个记号的位模式。
- 第 3 级，布局间不变：所有单元的逻辑记录逐字节相同（各单元的 `choices.jsonl` 比较相等）。

三级都成立时标签为 `physical`；第 2 级不成立时为 `nondeterministic_device`；第 2 级成立而第 3 级不成立时为 `logical_difference`。后两种情况下会列出有差异的请求，第一批不一致的行写入 `mismatch.jsonl`，对比不带物理标签，`physical run` 以退出码 1 结束。不一致意味着这一对失败；任何请求都不会被排除在统计之外。

布局间的逐位一致是相等性检查。它无法说明带缓存的计算本身是对的，因为每种布局都共用这一计算。torch 后端在会话开始时的适配器自检负责这一点：保留的状态从不被写入；一个候选单独打分与排在其他候选之后打分得到同样的位；分段计算与一次无缓存的完整计算在 `execution.selftest_tolerance`（`1/4`）之内一致。这个界限是防止严重错误（例如位置偏移错误）的护栏，不是相等性检查：两种计算使用不同的内核，不必逐位一致。

### 测量什么

块（chunk）是一个设备工作单位（一次决策、一次预取或一次哨兵）。它在空闲的流上开始，做一次主机到设备的传输，并以恰好一次同步结束。主机时间间隔来自 `time.perf_counter_ns`；观测到的时钟步长超过 1 微秒时，测量会话被拒绝。在每个块中，`pre_sync_ns`、`prep_ns`、`launch_ns`、`wait_ns` 和 `select_ns` 恰好划分 `service_ns`。

每个单元报告契约中的 20 个必需指标，各带一个状态：

| 指标 | 玩具后端 | torch，`--device cpu` | torch，`--device cuda` | 定义 |
|---|---|---|---|---|
| `gpu_ms` | simulated | not_measured | measured | 各块在设备时间线上的跨度之和；跨度包括设备空闲，不是忙碌时间 |
| `bytes_h2d`、`bytes_d2h` | simulated | not_measured | measured | 本软件包两个传输函数所复制张量的有效载荷字节；库或驱动内部的传输不计；权重只计一次，记在范围 `setup` 下 |
| `peak_hbm_bytes` | simulated | not_measured | measured | 块内分配器峰值的最大值与内存池的保留字节数，从不合并；设备上下文、库在分配器之外持有的内存，以及独占与共享设备内存之分，都不测量 |
| `peak_host_bytes` | not_measured | measured | measured | 整个进程的峰值工作集，包括准备阶段；只有在只运行一种布局的会话中才属于某个布局 |
| `planning_ms` | simulated | measured | measured | 决策步骤的主机工作（`prep_ns + select_ns`）；不能与模拟器的规划常数比较 |
| `queued_ms` | 节拍块中为 simulated | 节拍块中为 measured | 节拍块中为 measured | 开始处理时刻减计划释放时刻；在尽快模式下为 `not_measured`，那里不存在队列 |
| `verifier_cpu_ms` | not_measured | not_measured | not_measured | 不运行核验器 |
| `storage_read_bytes`、`storage_write_bytes` | measured | measured | measured | 读取的文件和写出的记录文件的大小 |
| `all_arrived` | measured | measured | measured | 重放的逻辑运行的到达数 |
| 九个结果指标 | not_measured | not_measured | not_measured | 逻辑保持不变，不产生判定 |

模型库在每一遍中复制过去的键和值；这项成本是每种布局都有的。每个块开始时不持有任何布局状态，所以块开始时已分配的字节只有权重。

### 流程与分类

- 一个会话就是一个进程，从不恢复。准备阶段和自检之后，一次不计入测量的预热运行第一种模式的每个单元，直到设备哨兵稳定或达到 `soak_max_rounds`；然后冻结调度，并打印一次测量块的预计时长。
- 一个单位是（模式，轮次，序列）。在一个单位内，各单元按拉丁方排列，所以每个单元都占据每个位置；单元 `on_demand-twin` 的配置与 `on_demand` 完全相同，是同布局对照。
- 每个块之前计时一次设备哨兵和一次主机哨兵；设备哨兵的极差除以中位数超过 `analysis.sentinel_range_flag` 时设置 `flags.drift`。标志只标记会话。无论是否有标志，都不修正任何数字，也不删除任何块。
- 对一个对比，D(u) 是单位 u 中两个单元的块均值之差；下限 F 是 twin 与 `on_demand` 之差的绝对值在各单位上的最大值。规则 `twin_envelope/0.1.0`：单位数少于 `analysis.min_units`、会话不完整或一致性标签不是 `physical` 时为 `not_classified`；D(u) 的中位数不为零、至少 `analysis.sign_min` 比例的单位与它同号、且其大小超过 F 时为 `outside_noise`；否则为 `within_noise`，输出为落在同布局下限 F 之内，F 是这个会话能够显示的最小差异。从不输出「no difference」字样。F 取自 `on_demand` 的块，所以对 `reuse` 和 `combined`，它可能低估噪声。
- `analysis.primary` 中标为主要的四个对比由 `run` 和 `compare` 输出；每个对比都在 `summary.json` 中。不计算 p 值。会话是重复单位：至少运行三个，每个都在新进程中，各用自己的 `--session` 序号；`compare` 逐个列出它们，从不合并。

### 两种模式

- `asap`：每一项在前一项完成时发出。它回答工作量的问题：包含所有范围的块墙钟时间，以及它在路径上与路径外时间之间的划分。没有队列。
- `paced`：开环重放日志中的决策时刻，按比例缩放，使试运行的负载等于 `pace.target_load`。依赖事件的释放不晚于需要它的第一个请求。它为每个请求记录排队等待和相对于释放时刻的延迟。释放计划来自模拟轨迹；相对于它测得的等待是测量值。设备在空闲窗口中可能降到较低的功耗状态，汇总把这一点作为混杂因素说明。

### 玩具后端与 torch 后端

| | 玩具后端 | torch 后端 |
|---|---|---|
| 库 | 只用标准库 | `torch`、`transformers`、`tokenizers`、`safetensors`（可选依赖组 `torch`） |
| 模型 | 无：假时钟上的一个有状态引擎 | 一个本地模型目录，按大小和 SHA-256 固定 |
| 数字 | 每项成本都是模拟的，来自 `configs/physical.json` 中 `toy` 块的成本常数；文件字节数和到达数是测得的；两个会话给出逐字节相同的记录和汇总 | 在一台机器上、一个会话中测得 |
| 输出和 `summary.md` 的第一行 | `SIMULATED PHYSICAL:` 横幅 | `MEASURED on one machine in one session:` 横幅 |
| 在哪里运行 | 测试工作流的每个平台 | 只在装有可选库并有固定文件的地方 |

两条横幅全文：

- `SIMULATED PHYSICAL: toy backend on a fake clock; no model and no device ran; every cost is simulated; only byte counts of files and arrival counts are measured; not a project result.`
- `MEASURED on one machine in one session: physical quantities of a frozen scoring workload; logic held fixed; no verdict produced; not reference values and not a project result.`

在玩具后端上 twin 与 `on_demand` 完全相同，所以下限为零，标签只说明模拟成本如何变化。两个后端都不给出设备的参考值。

### 命令

```
python -X utf8 -B -m rsi physical pin --model-dir DIR [--out configs/model.local.json] [--dtype float16] [--prepend-token-ids 1,2]
python -X utf8 -B -m rsi physical run --config configs/physical.json --backend toy|torch [--device cuda|cpu] [--model-config FILE] [--session N] [--runs-root runs] [--layouts NAME,NAME] [--smoke]
python -X utf8 -B -m rsi physical compare SESSION_DIR [SESSION_DIR ...] [--out DIR] [--config FILE]
```

| 命令 | 选项 | 退出码 |
|---|---|---|
| `physical pin` | `--model-dir DIR`（必需；仓库之外的本地目录）；`--out FILE`（默认 `configs/model.local.json`；在仓库内只能是 `configs/<name>.local.json` 或 `runs/` 下的路径）；`--dtype`（只能是 `float16`）；`--prepend-token-ids`（逗号分隔的整数，默认没有） | 0 已写出固定文件；1 模型目录被拒绝（不允许的文件、仓库内的目录、缺少必需的文件）；2 用法错误 |
| `physical run` | `--config FILE`（必需）；`--backend toy\|torch`（必需）；`--device cuda\|cpu`（用于 torch 后端，默认 `cuda`；玩具后端忽略它）；`--model-config FILE`（只用于 torch，默认 `configs/model.local.json`）；`--session N`（默认 0）；`--runs-root DIR`（默认 `runs`）；`--layouts NAME,NAME`（把单元限制为这些布局；twin 随 `on_demand` 保留）；`--smoke`（每个序列的前 8 个请求、第一种模式的一轮、没有节拍块） | 0 会话完整且一致性标签为 `physical`，无论各布局成本如何；1 `logical_difference`、`nondeterministic_device`、配置无效、会话不完整，或测量开始后出错；2 用法错误（已存在且非空的会话目录、未知的布局名、仓库内不在 `runs/` 下的运行根目录）；3 没有测量任何东西（下列原因码之一，或一个保留值） |
| `physical compare` | 一个或多个会话目录；`--config FILE`（会话所用配置不在 `configs/` 下时需要）；`--out DIR`（写出 `compare.json` 和 `compare.md`） | 0 每个会话都能重新推导且标签为 `physical`；1 不一致、会话不完整或其他标签；2 用法错误 |

退出码 3 的原因码：`backend_missing`、`device_unavailable`、`stack_unsupported`、`clock_too_coarse`、`environment_refused`、`model_config_missing`、`model_placeholder`、`model_missing`、`model_changed`、`model_unexpected_file`、`model_refused`、`model_remote_code`、`device_memory`、`adapter_selftest`、`workload_ceiling`。在后端启动之前的拒绝（缺少固定文件、缺少库、没有设备、模型文件与固定文件不符）不留下会话目录，所以重复同一条命令会给出同样的原因和退出码 3。启动之后的拒绝（自检失败、负载超过上限）发生在任何测量之前，并会写出一个会话目录，其 `session.json` 的状态为 `refused`；此后再次尝试需要新的 `--session` 序号。

`--smoke` 和 `--layouts` 把会话标为 `preregistered: false`。在已提交的轨迹中，每个 `library_change` 都在其序列的第八个请求之后，所以冒烟会话只覆盖 `sequence_start` 处的预取。

其他入口对物理命令的目录给出指向 `physical compare` 的提示，并以退出码 2 结束：对单元目录的 `replay`、对单元清单的 `validate-manifest`，以及对单元目录的 `summarize`（需要 `--out` 才会到达这项检查）。`run-arm --arm B0` 和 `--arm B1` 以退出码 3 结束。

### 会话写在哪里

`<runs root>/physical/<12 hex of the effective config digest>-s<session index>/`：

- `config.json`：冻结的有效配置（已提交的配置、模型记录、后端类型和设备类别；不含路径）；
- `session.json`：状态（`complete`、`incomplete` 或 `refused`）和原因、各摘要、单元、种子、覆盖项、预热、标志、文件哈希；
- `schedule.json`：冻结的块顺序和节拍参数；
- `host.json`：主机、设备和模型的事实、准备时间、底线、自检和同步检查；不进入任何哈希，也是唯一含有设备事实的文件；
- `logic/`：重新生成的模拟逻辑运行；
- `workload.json`、`workload.text.jsonl`、`tokens.json`、`workload.tokens.jsonl`：文本负载和记号负载；
- `chunks.jsonl` 和 `blocks.jsonl`：每个块（chunk）一行、每个测量块（block）一行；
- 每个单元（`recompute`、`on_demand`、`on_demand-twin`、`prefetch_deps`）：`manifest.json`、`choices.jsonl`、`hashes.json`，不一致时还有 `mismatch.jsonl`；
- `summary.json` 和 `summary.md`，第一行是横幅。

运行根目录是 `runs/`（git 忽略）或仓库之外的目录；设备清单和每个测得的数字都留在那里。仓库中没有任何文件含有测量值。

### 安装可选库

核心部分除 Python 外不需要任何东西。要使用 `--backend torch`，先安装适合你的设备的 torch 构建，再安装可选依赖组：

```
python -m pip install -e ".[torch]"
```

该依赖组列出 torch 2、transformers 5、tokenizers 0 和 safetensors 0，即适配器支持的主版本；其他主版本会被拒绝（`stack_unsupported`）。它不带设备构建标记。运行时不下载任何东西：模型目录在本地，离线变量在第一次导入之前设置，并且当 hub 库不报告离线模式时后端拒绝启动。用 `physical pin` 写出固定文件（或把 `configs/model.example.json` 复制为 `configs/model.local.json` 并填写）。

### torch 后端的测试

`tests/test_torch_backend.py` 中的测试分为四类：`LoaderContract` 不需要可选库；`CpuTier` 需要它们；`DeviceTier` 还需要 `RSI_PHYSICAL_DEVICE_TESTS=1` 和一台设备；`PinnedModelTier` 还需要一个模型固定文件，即 `configs/model.local.json` 或 `RSI_PHYSICAL_MODEL_CONFIG` 指定的文件。它的冒烟测试构造一份缩小的配置（两个序列、一轮预热），接受任何一致性标签。测试工作流中没有任何作业安装可选库，所以这些测试只在装有它们的地方运行，设备测试还要求有设备和模型固定文件：

```
RSI_PHYSICAL_DEVICE_TESTS=1 RSI_PHYSICAL_MODEL_CONFIG=<pin file> HF_HUB_OFFLINE=1 python -X utf8 -B -m unittest discover -s tests -t .
```

### 在设备上运行

- 设备上的会话：`HF_HUB_OFFLINE=1 python -X utf8 -B -m rsi physical run --config configs/physical.json --backend torch --device cuda --model-config configs/model.local.json --session 0`。该命令在预热之后打印测量块的预计时长。加 `--smoke` 可做一次简短检查。
- 使用外接电源，并关闭其他使用该设备的应用。同时驱动显示器的设备，会与显示共享内存和时间。电源来源、驱动版本和进程优先级记为 `not_recorded`。
- 在仓库根目录下不带 `-I` 运行解释器，或者安装本软件包：带 `-I` 时，工作目录不在导入路径上。

## 实时层（阶段 `fixed_library_online`）

入口 `python -m rsi live` 在真实时钟上运行臂 A0、A1 和 A2。一个冻结的本地模型在每个决策点给固定菜单的选项排序，两个长驻的 Lean 进程在真实截止期下检查各臂的方案。它的数字是在一台机器上测得的，或根据在该机器上测得的表预测出来的；它们留在运行根目录下，从不进入本仓库。

### 问题与不主张的内容

在冻结模型为固定菜单打分、Lean 在真实截止期下检查每个通过词法层的已提交方案的条件下，A0、A1 和 A2 各自有多少到达能按时交付并经过独立检查？在这些夹具上，是否有某一对臂之间存在差异？实时层还回答常驻检查器能否充当核验器（门槛 G1），并测量实时结果与根据预备阶段的表算出的预测在多大程度上一致。

`live run` 首先输出这条横幅，每份实时汇总（`summary.md`）也以它开头：

`MEASURED on one machine: live arms with a frozen scorer and Lean checks under real deadlines; every check file was checked in the pilot, so live runs add timing, not new verdicts; not a result beyond these fixtures, this model and this machine.`

每份实时汇总（`summary.md`）以这份「不主张」列表结尾，`summary.json` 在 `not_claimed` 下保存这份列表：

- `no verified recursive improvement, cross-family transfer or change of the scorer's ability is claimed`
- `no learner gain is claimed where a fixed rule over the same visible history gives the same choices`
- `nothing is claimed beyond these fixtures, this model, this machine and this budget`

它的措辞行说明：每个检查文件都在预备阶段检查过，所以实时运行增加的是真实的时序、队列和资源，不是新的判定；打分器的选择是它冻结的顺序，不是以题目为条件的技能；`Any A2 - A1 difference is read as use of failure history, never as a learner gain; the fixed-history diagnosis says whether a fixed rule over the same counts reproduces A2's greedy choices, and the learner flag repeats it only when at least 3 merged clusters are informative.`；并且在最多 2 个有信息量的合并簇下，任何区间都不支持超出这些夹具的陈述。

### 冻结打分器

- 一个本地模型，像物理层那样固定（先 `physical pin`，再 `--model-config`），在 torch 后端上以布局 `on_demand` 和 `configs/physical.json` 的执行设置运行。它只打分，不生成任何内容。没有任何已提交的文件指明模型；一个块只记录模型记录的摘要。
- 在一个决策点，打分器在每个臂中收到相同的请求：语法和绑定器在该处允许的每个选项，按菜单顺序，在任何排除之前。提示 `menu-score/0.2.0` 包含菜单前言、空的库、带声明的可见命题、状态类型，以及第一步之后已经选定的各步；它不含题目 ID、划分、题族、来源、历史、反馈、Lean 消息、时钟、队列或预算。每个选项单独按平均记号对数概率打分（`mean_token_logprob/0.1.0`），在 32 位模式上用精确分数计算；平局取菜单位置靠前的。
- 打分器只排序。各臂把它的排序用作第一个平局决胜规则，而 Lean 收到的仍然只有固定菜单的渲染：被选中的步骤由动作菜单渲染，从不由模型渲染，检查器拒绝不在其哈希许可清单上的每个检查文件。
- 打分表（`live wtable`，门槛 G2）包含每个决策点两次。每个实时打分都与它比较（`table_match`）；不一致时块被标记为 `nondeterministic_device`。`live calibrate` 和 `live run` 拒绝用另一个模型做成的打分表（退出码 3）。

### 方案与尝试引擎

- `configs/stage3.json` 的语法 `menu-grammar/0.1.0` 依照菜单的动作类型：在状态 `open` 下是一个关闭动作、一个引入动作或陷阱；引入之后是一步；一步之后是一个结论动作、一个关闭动作或陷阱；最多 3 步。用确定性绑定器，这在 34 道题上给出 332 个方案；其中 48 个以陷阱结尾，被词法层拒绝，于是剩下 284 个不同的检查文件，打分表有 62 个决策点，其中 48 个有不止一个选项。这些计数只由已提交的夹具、菜单和语法决定。
- 一次尝试每次做一个决策，终止性的选择会提交整个方案。一次尝试从它的第一个决策起占用证明者槽位（打分器和路由器），直到提交或停止；某道题的下一次尝试排到队列末尾，和阶段 1 一样。每道题最多 6 次尝试，每次尝试最多 4 个决策。
- 在一道题之内，引擎对每个臂一视同仁地记住检查器归咎过的每个 (状态类型, 动作)（`tried_failed`），并去掉之后在步数上限内无法完成任何方案的非终止选项（`dead_end`）；这些不是路由器的特征。没有选项剩下时，尝试停止（预算过滤去掉过选项时为 `safe_fallback_stop`，否则为 `no_eligible`）。

### 臂 A0、A1 和 A2

实时臂是新的策略版本；阶段 1 的类和阶段 1 的参考哈希都不依赖它们。在一个决策点，三个臂看到相同的上下文：经过语法、绑定器和引擎记忆之后剩下的选项；打分器的排序和精确均值；每个选项的估计和预期的排队等待；以及在该决策时可见的训练阶段题目的反馈行，连同它们所指的决策和每次检查器拒绝所归咎的步骤。

| 臂 | 策略 | 读取 | 选择与更新 |
|---|---|---|---|
| A0 | `reset/0.2.0` | 题目的可见视图、打分器的排序和引擎的记忆；没有历史，没有预算过滤 | 按打分器排序的第一个选项，概率 1；不更新任何东西 |
| A1 | `fixed-live/0.2.0` | 与 A2 相同的行；它的规则统计在同一 (桶, 状态类型) 下用过某个选项、并按时被接受的可见方案 | 计数最大的选项，平局依次按打分器的排序、`prior_rank` 和动作 ID，在预算过滤之后，概率 1；不更新任何东西 |
| A2 | `online-fixed-menu/0.2.0` | 相同的行 | 每个 (桶, 状态类型, 动作) 上一个先验为 (1, 1) 的 Beta-Bernoulli 后验，取后验均值最大者，平局同 A1，在预算过滤之后；训练阶段探索率 `1/10`，评估阶段不探索，抽样带种子且不依赖时序；每条训练阶段的行只用一次来更新（奖励 1：该尝试的每个决策记一次成功；奖励 0：检查器归咎其步骤的那个决策记一次失败），在第一个评估决策时冻结，并在每个块开始时清空 |

- 奖励规则 `judged_reward/0.1.0`：两个检查器都按时接受的方案为 1；检查器拒绝为 0，包括在任何检查之前的拒绝；迟到的接受、`timed_out`、方案中途停止（`inapplicable`）、`cancelled`、`infra_error`、`pending` 和 `not_attempted` 都没有奖励。
- 预算过滤 `estimate_plus_queue_vs_grace/0.2.0` 去掉估计加预期排队等待超过距宽限截止点剩余时间的选项。宽限为 2.5 D 时，它基本上在截止期之后才起作用，所以 A1 - A0 是历史对比加上截止期后的停止，不是实时状态的对比。
- `live run --arms` 接受 A0、A1 和 A2；A3、A4、B0、B1、M0 和 M1 的退出码为 3。

### 两个常驻检查器与「独立检查」

- 检查器 A 检查每个通过词法层的已提交方案；在做出终止性选择之前就停止的尝试不提交任何东西。检查器 B 是一个单独的进程，只接收 A 接受过的方案，并对完全相同的字节再检查一次。两者都是 `rsi.verifier.LeanSessionChecker`：各自是一个长驻的 Lean 进程，每个块都重新启动；它只导入一次夹具模块（`Mathlib` 和 `RsiLean.Common`），然后对每个请求在一个新的命令状态中精化一个检查文件，把新常量经内核重放，并以 `lean --json` 输出的形式返回 Lean 的消息。判定来自新起进程核验器的判定函数（`LeanVerifier._judge`）；接受还要求内核重放为 `ok`，且重放前后的公理相同（否则为 `infra_error` `replay_disagrees`）。[SECURITY.md](SECURITY.md) 描述了该进程、它的协议和它的限制。
- 在发送任何内容之前，请求要通过 `LeanVerifier` 的预检（使用会话环境指纹和答案复用规则），并且它的检查文件必须在哈希许可清单上：即判定表中某个检查文件的 SHA-256，且属于同一道题（否则为 `not_allowlisted`）。以陷阱结尾的方案在任何检查之前就被拒绝，原因为 `forbidden_token`（与词法层给出的相同），没有任何进程参与。
- 规则 `first_error_step/0.2.0` 指明一次拒绝归咎于哪一步：某一步的行内的错误，或某一步内部某个 `by` 处的 `unsolved goals`，归于该步；定理的 `by` 处的 `unsolved goals` 归于最后一个顶层步；在所有步之外的其他错误变为 `infra_error` `lean_error`。
- 每个实时判定都立即与判定表中同一检查文件的行比较（判定、原因和失败步）。不一致为 `infra_error` `table_disagrees`，并标记该块；B 的判定与 A 不同（`recheck_disagrees`）时也是如此。
- 一个到达恰好在以下条件全部成立时计为按时并经独立检查（y = 1）：A 接受；B 接受了完全相同的字节；B 的响应时间戳不晚于截止期；判定表中这些字节的新起进程判定为接受（两个新起进程，标签 `lean_kernel` 和 `lean_recheck`）。这里的「独立」指 B 是同一个固定检查器的另一个进程，它没有参与生成，只收到最终方案；它不是另一种实现。证书带有标签 `lean_session` 和 `lean_session_recheck`，以及 `"simulated": false`。

### 预备阶段：门槛 G1 和 G2

- `live table` 为全部 284 个检查文件建立判定表：一个新进程按排序后的顺序做第一轮常驻检查；另一个新进程按用日程种子打乱的顺序做第二轮常驻检查；新起进程一方，即 `LeanVerifier.verify` 本身检查每个文件，接受时用两个新起进程，同时最多 `--parallel` 个；以及一次重叠探测：两个新检查器先各自单独检查被接受的文件，再同时检查（同时检查时的服务时间中位数除以单独检查时的中位数，就是预测在两个检查器都忙时所用的因子）。当对每个检查文件，两轮常驻检查和新起进程在判定、原因、公理、失败步和消息摘要上都一致，且每道题的文件都报告同一个目标类型哈希时，门槛 G1 通过。G1 未通过时，常驻检查器不能充当核验器，流程在校准之前停止；后续命令都不读取 `g1.json`，所以停不停由你决定。
- `live wtable` 用一个模型分两轮为每个决策点打分。当两轮在每个点上给出相同的位摘要时，门槛 G2 通过。第二个模型（`--role secondary`）只进入预测。

### 预算

- 只有一个参数是自由的：截止期 D = 4u（`budget_rule.deadline_units`）。单位 u 由 `live calibrate` 测量：在 15 道训练题和开发题的三个校准块上，每个决策的打分器延迟中位数加上每次检查的检查器 A 服务时间中位数（规则 `unit_rule/0.1.0`）；保留集题和 diag 题从不进入。一个校准块用 A0 的规则按目录顺序把这些题各运行一次，间隔 12 u0，其中 u0 是打分表的延迟中位数加上训练题和开发题检查文件的常驻服务时间中位数。留一题法得到的 u 值会报告，但不使用。
- 其余一切都由 u 和已提交的规则决定。阶段 1 时间线上的每个时间（到达偏移、迟到宽限、阶段间隔、运行截止点）都乘以 D 与阶段 1 截止期 80 毫秒之比，所以宽限为 2.5 D，运行截止点在最后一个截止期之后 12.5 D；依序列不同，一个块从第一次到达到运行截止点跨越 123.5 D 到 134.75 D。每个选项的估计（`estimate_rule/0.1.0`）来自校准，以及训练题和开发题检查文件的常驻服务时间，其中不含任何判定。固定值：每道题 6 次尝试，每次尝试 4 个决策，不取消，准入队列 1000，打分器、A 和 B 各一个槽位，以及 20 毫秒的水位延迟（`watermark/0.1.0`：一个定时事件只在所有更早时间戳的完成事件都已取走之后才处理）。
- 规则 `budget_rule/0.2.0` 在任何登记的块之前固定预算：`live predict` 需要 `live calibrate` 写出的校准（估计由它自己推导），`live run` 需要校准和 `estimates.json`，每个块的清单都带有校准的摘要。在同一个阶段 3 根目录下再次校准会改变这个摘要，`live summarize` 会拒绝其块混用不同校准的日程。

### 预测，以及实时结果如何与它比较

- `live predict` 在虚拟时钟上运行同一个实时核心，以判定表和打分表作为工作者：没有 Lean，没有模型，也没有设备。对 200 次抽样中的每一次（`prediction.draws`；`--draws N` 可设其他次数），它抽取一个检查器因子和一个打分器因子，各自在 [4/5, 3/2] 上均匀分布；每次检查的服务时间从判定表中该文件的常驻样本里抽取（另一个检查器忙时乘以重叠因子），每次打分器延迟从校准样本里抽取，并推导出路由器种子。单元为截止期 2u、3u、4u、6u 和 8u，以及去掉所有 diag 到达的 4u。臂为 A0、A1 和 A2；对照为 A0-static（用打分器在训练点和开发点上平均的顺序的 A0）、A0-prior（用菜单的 `prior_rank` 的 A0）和把迟到接受计为成功的 A1；以及 A2 的 12 个变体（迟到接受为 null、0 或 1；拒绝的归咎给被归咎的步骤或给每个决策；评估阶段探索率 0 或 1/10）。第二个模型在其打分表存在时只运行这三个臂。对主模型而言，这是 4 个序列中每个序列各 200 x 6 x 18 个虚拟块。
- 它写出 `prediction.json` 和 `prediction.md`，两者都带这条横幅：
  `PREDICTED (simulated from measured tables): the live core on a virtual clock with table workers; not a measurement and not a result beyond these fixtures, this model and this machine.`
  `prediction.json` 包含每个 (模型, 单元, 臂, 序列, 题目) 的 P(Y=1)，以精确分数表示；题目类别（floor：没有被接受的方案；ceiling：由打分器的首选组成的方案被接受；contested：其余）；以及每个对比的稳健正例、稳健负例和由时序决定的键。当 P(Y=1) 至少为 19/20 或至多为 1/20 时，一个键是稳健的。没有稳健正例的对比被标为 `not testable here (gap)`。
- 日程规模（`robust_difference/0.1.0`）：当某一对臂在 4u 下对主模型有一个稳健不同的非 diag 键时为 24 个块（3 个臂 x 2 套种子 x 4 个序列），否则为 6 个块（3 个臂 x 2 套种子，在 `seq_00` 上）。第一次 `live run` 根据预测写出 `schedule.json`；(种子集, 序列) 单元按用日程种子打乱的顺序排列，臂在一个单元内轮转（`latin_square/0.1.0`）。
- `live summarize` 按规则 `spread_rule/0.1.0`，对每一对臂和每个非 diag 键（序列, 题目）把实时结果与预测比较：
  - 已确认：预测认为该键对两个臂都稳健且 Y 不同，两个臂的实时 Y 在两套种子下都等于预测，且两个臂的决策路径不同；
  - 队列造成：同上，但决策路径相同，所以差异只是由排队等待造成的；
  - 由时序决定：在预测认为由时序决定的键上出现的实时差异；
  - 预测失败：在预测认为稳健相等的键上出现的实时差异，或者在预测认为稳健不同的键上，实时结果与预测不符；
  - 未预测（在 `summary.json` 中）：在没有预测的键上出现的实时差异。

  一对臂只要有至少一个已确认的差异，就有分离（spread）。A/A 底线（`aa_floor/0.2.0`）是 A0 或 A1（它们不抽随机数）的 fixed 块与 alt 块之间 Y 不同的非 diag 键的最大数目。固定历史诊断（`fixed_history/0.1.0`）从日志重建 A2 每个决策的上下文，并在其上运行三条固定规则；第三条按 A2 的后验均值、以 A2 的平局规则为同样的可见计数排序，这正是 A2 的贪心规则。当已确认的键落入少于 3 个合并簇（`clusters/0.1.0`）时，学习者标志为 `underpowered`；当第三条规则重现 A2 的每个贪心选择时为 `fixed_rule_reproduces`；否则为 `reportable`。

### 主机守卫

- 在 `live table`、`live calibrate` 和 `live run` 启动 Lean 或打分器之前，以及在每个块开始时（此时打分器已加载，块的检查器还没有启动），一个守卫读取主机的普查：只有计数，从不含名称、路径或进程 ID。当运行中名为 `lean` 的进程多于 `guards.other_lean_processes` 允许的数目，或可用内存低于 2 x `guards.checker_reserve_bytes` + `guards.host_headroom_bytes` 时，它拒绝（退出码 3；该块什么都不启动）。这些值在 `configs/stage3.json` 中。
- 守卫之后，环境检查（库路径上的 `.olean` 摘要和 `Common.lean` 的 SHA-256，对照工具链记录）在每个块开始时运行，结束时再运行一次。开始时失败则以退出码 3 结束，什么都不启动；结束时失败则把该块标为不完整（`env_end_failed`），并以新的序号重新运行。分辨率粗于 1 毫秒的时钟也会被拒绝。
- `guards.device_headroom_bytes` 不被任何代码读取：没有设备内存守卫。在既不提供进程列表也不提供内存读数的平台上（macOS），守卫两者都看不到，于是让每个块都启动。

### 命令

```
python -X utf8 -B -m rsi live table [--config FILE] [--runs-root DIR] [--parallel N]
python -X utf8 -B -m rsi live wtable [--config FILE] [--runs-root DIR] [--model-config FILE] [--device cuda|cpu] [--role primary|secondary]
python -X utf8 -B -m rsi live calibrate [--config FILE] [--runs-root DIR] [--model-config FILE] [--device cuda|cpu]
python -X utf8 -B -m rsi live predict [--config FILE] [--runs-root DIR] [--draws N]
python -X utf8 -B -m rsi live run [--config FILE] [--runs-root DIR] [--model-config FILE] [--device cuda|cpu] [--continue] [--max-blocks N] [--smoke] [--arms A0,A1,A2]
python -X utf8 -B -m rsi live audit BLOCK_DIR
python -X utf8 -B -m rsi live summarize STAGE3_ROOT --out DIR
```

| 命令 | 选项 | 退出码 |
|---|---|---|
| `live table` | `--config FILE`（默认 `configs/stage3.json`，`audit` 和 `summarize` 之外的每个子命令都如此）；`--runs-root DIR`（默认 `runs`，同上）；`--parallel N`（同时运行的新起进程数，从 1 到 `verification.table_parallelism_max`，默认 3） | 0 判定表已写出且 G1 通过；1 G1 未通过、判定表有问题，或有检查器没有启动；2 用法错误；3 工具链记录、会话记录、Lean 可执行文件或守卫不可用，什么都没有启动 |
| `live wtable` | `--model-config FILE`（默认 `configs/model.local.json`）；`--device cuda\|cpu`（默认 `cuda`）；`--role primary\|secondary`（默认 `primary`） | 0 打分表已写出且 G2 通过；1 G2 未通过；2 用法错误；3 模型固定文件、可选库或设备不可用 |
| `live calibrate` | `--model-config FILE`；`--device cuda\|cpu` | 0 校准和估计已写出；1 预备阶段的某张表缺失或无效，或某个校准块被标记、不完整或崩溃（文件照样写出，除非这些校准块没有产生任何打分器样本或任何检查器样本：不要继续）；2 用法错误；3 记录、打分器、守卫、环境或时钟不可用，或打分表是用另一个模型做成的 |
| `live predict` | `--draws N`（默认 `prediction.draws`） | 0 预测已写出；1 表或校准缺失或无效；2 用法错误 |
| `live run` | `--model-config FILE`；`--device cuda\|cpu`；`--continue`（继续一个已开始的日程）；`--max-blocks N`（本次调用最多 N 个块）；`--smoke`（在 `seq_00` 上用种子集 `smoke` 运行一个 A2 块，不进入任何分析）；`--arms LIST`（默认 `A0,A1,A2`：只运行这些臂的块） | 0 运行过的每个块都完整且未被标记；1 有块被标记、不完整或崩溃（仍会写出），或缺少预备阶段的文件；2 用法错误（未知的臂，`--max-blocks` 小于 1）；3 请求了 A3、A4、B0、B1、M0 或 M1，记录、打分器、守卫、环境或时钟不可用，打分表是用另一个模型做成的，没有预测，或一个已开始的日程没有带 `--continue` |
| `live audit` | `BLOCK_DIR`，即 `<stage-3 root>/blocks/` 下的一个块 | 0 每个检查和证书都与判定表一致；1 否则，或缺少 `checks.jsonl` 或 `certificates.jsonl`，或没有判定表；2 用法错误，或不是实时块 |
| `live summarize` | `STAGE3_ROOT --out DIR` | 0 汇总已写出；1 拒绝：没有日程或会话记录、某个块没有完整的运行，或块混用了不同的配置、判定表、打分表、打分器记录或校准；2 用法错误 |

- `python -m rsi replay BLOCK_DIR` 重放一个日程中的块或冒烟运行的块：检查不变量 I1-I16，其中包括记录哈希（I12：`hashes.json` 必须恰好给出九个记录文件的哈希，缺失的记录文件按空日志计算哈希）、从记录的上下文重新推导每个决策（I13）、记录的打分对照打分表（I14）、证书对照判定表（I15）以及处理顺序（I16）。它把时序照记录取用，并列出它无法重新推导的内容。每条不变量都经过检查且成立时退出码为 0；有不变量不成立，或因输入缺失而无法检查时为 1（缺失的可以是 `hashes.json`、块的 `config.json` 或 `block.json`、`processing.jsonl`，或预备阶段的一张表，`replay` 在块所属阶段 3 根目录的 `pilot/` 中查找这些表）。`replay` 只从 `manifest.json` 读取阶段：它既不把清单中的配置摘要与 `config.json` 比较，也不把清单中的表摘要与预备阶段的表比较；`processing.jsonl` 不在 `hashes.json` 之内，所以 I16 检查的是现有各行的顺序，而不是有没有缺行。校准块和崩溃的块没有清单：`replay` 拒绝它们（退出码 2），`live audit` 为校准块找不到判定表（退出码 1）。阶段 3 根目录不是块：`replay` 和 `summarize` 以退出码 2 回应它，并指向 `live summarize`。
- 环境变量：`RSI_LEAN_TOOLCHAIN_FILE` 指定工具链记录，`RSI_LEAN_SESSION_FILE` 指定会话记录；`live table`、`live calibrate` 和 `live run` 读取这两者，关于 Lean 不读取其他任何东西。模型固定文件来自 `--model-config`。
- 会话记录是一个本地 JSON 对象，含六个正整数：`request_timeout_ns`（单个请求的墙钟兜底）、`request_cpu_ns`（它的 CPU 上限）、`response_bytes`（最大的回复行）、`memory_bytes`（Windows 作业对象的单进程内存上限）、`address_space_bytes`（POSIX 上的 `RLIMIT_AS`）和 `start_timeout_ns`（一个进程最多可以用多久变为就绪）。以 `_` 开头的键是注释；其他键、浮点数、布尔值或缺少的键都会被拒绝。`configs/lean_session.example.json` 给出示例值，不含路径，Lean 工作流原样使用它。
- 第一次之后的每次 `live run` 都要带 `--continue`，直到 `schedule.json` 中的每个块在 `session.json` 中都有一次完整的运行；找不到剩余块的调用什么都不运行，并以退出码 0 结束。崩溃的块会被保留，并以下一个序号整体重新运行。

### 运行写在哪里

所有内容都写入 `<runs root>/stage3/<12 hex of the config digest>/`。请把 `runs/`（git 忽略）或仓库之外的目录用作运行根目录；`live` 不拒绝其他位置（见「已知缺口」）。

- `pilot/`：
  - `verdict_table.json`（每个检查文件：题目、步骤、`check_file_sha256`、一致后的判定字段、每轮 `p1`、`p2`、`fresh_p1` 和 `fresh_p2` 的字段、常驻服务样本）、`messages.jsonl`（两轮常驻检查的 Lean 消息行，只用于诊断）、`overlap.json` 和 `g1.json`；
  - `wtable_primary.json`、`wtable_secondary.json`、`g2_primary.json` 和 `g2_secondary.json`（每个决策点和每轮：选项、记号数、精确的和与均值、位摘要、排序、间隔、延迟）；
  - `calibration.json`（u、两个中位数、留一题值、样本）和 `estimates.json`，校准块在 `blocks/A0-calibration-<sequence>-r<k>/` 下；
  - `prediction.json` 和 `prediction.md`；
  - 检查器的工作目录（`lean/`、`s1/` 到 `s4/`、`cal/`），其中有检查器脚本和新起进程的检查文件。
- `schedule.json`（块的顺序，由第一次 `live run` 写出）、`session.json`（每个块的每次运行及其状态、标志和目录；一个块的第一次完整运行是它的分析运行）和 `lean/`（工作目录）。
- `blocks/<arm>-<seed set>-<sequence>-r<k>/`：
  - `manifest.json`：一个 `LiveManifest`，含契约键、代码、夹具、配置、两张表和校准的摘要、核验范围、模型记录的摘要以及各因子；
  - `config.json`、`block.json`（块的规格、模式和预算）；
  - `events.jsonl`、`decisions.jsonl`（每个决策连同其实时上下文：它之前的步骤、打分器的排序和均值、估计、排队等待和可见的反馈 ID）、`attempts.jsonl`、`feedback.jsonl`、`certificates.jsonl`、`artifacts.jsonl` 和 `library.jsonl`（只有基础库）；
  - `checks.jsonl`（每次检查：角色、一个不透明的实例序号、检查文件的 SHA-256、提交、开始、完成和处理的时间、服务时间、CPU、峰值内存、判定、原因、首个错误、失败步、消息摘要（从不含 Lean 的文本）、公理、重放、类型哈希、重启、丢弃、判定表中的判定）和 `scores.jsonl`（每个打分请求：选项、记号数、精确的和与均值、位摘要、排序、间隔、时间、设备时段、传输字节数、`table_match`）；
  - `processing.jsonl`（处理顺序和水位延迟）、`hashes.json`、`host.json`（打分器和检查器的启动与关闭事实，不含路径；不进入任何哈希）、`sentinels.json` 和 `census.json`。
- `live summarize` 把 `summary.json` 和 `summary.md` 写到 `--out`；也请把它们放在运行根目录下。

本仓库没有任何文件含有测得或预测的数字。工具链记录、会话记录、模型固定文件、各张表、校准、预测和每个块都留在运行根目录下或仓库目录树之外。

### 重现整个流程

按以下顺序在仓库根目录运行各步，并且在一台安静的机器上（没有其他 Lean 进程，空闲内存足以通过守卫）。在按「手动运行检查」准备好的 Lake 项目中用 `lean_fixture_check.py check --write-toolchain` 写出工具链记录，限制取 Lean 工作流传入的值（`--timeout-s 300 --memory-bytes 17179869184`）：`live table` 的新起进程一方按记录的限制运行，同时最多三个进程。按 `configs/lean_session.example.json` 的键写一份会话记录，并用 `physical pin` 写一个模型固定文件。把尖括号中的名称换成你自己的文件，把 `<config12>` 和 `<block>` 换成输出中给出的目录名。

```
export RSI_LEAN_TOOLCHAIN_FILE=<toolchain record>
export RSI_LEAN_SESSION_FILE=<session record>
python -X utf8 -B -m rsi live table --parallel 3
python -X utf8 -B -m rsi live wtable --role primary --model-config <model pin>
python -X utf8 -B -m rsi live wtable --role secondary --model-config <second model pin>
python -X utf8 -B -m rsi live calibrate --model-config <model pin>
python -X utf8 -B -m rsi live predict
python -X utf8 -B -m rsi live run --smoke --model-config <model pin>
python -X utf8 -B -m rsi live run --max-blocks 3 --model-config <model pin>
python -X utf8 -B -m rsi live run --continue --max-blocks 3 --model-config <model pin>
python -X utf8 -B -m rsi live audit runs/stage3/<config12>/blocks/<block>
python -X utf8 -B -m rsi replay runs/stage3/<config12>/blocks/<block>
python -X utf8 -B -m rsi live summarize runs/stage3/<config12> --out runs/stage3/<config12>/summary
```

- 只有在退出码为 0 之后才进行下一步。当 `live table` 输出 `G1 FAILED` 时，常驻检查器不能充当核验器，流程到此为止。第二次 `live wtable` 是可选的。
- 重复带 `--continue` 的调用，直到没有剩余的块，并对每个块运行 `live audit`，对每个有清单的块运行 `replay`（崩溃的块没有清单）。冒烟块不进入任何分析。
- `live table` 为每个检查文件启动一个新起的 Lean 进程，为每个被接受的文件再启动一个，每个进程都要导入 Mathlib；这张表需要多长时间视机器而定。每个实时块持续其序列的跨度（123.5 D 到 134.75 D），再加上它的两个检查器的启动和两次环境检查。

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

物理命令的玩具会话（第 14 和 15 行；模拟，假时钟，是用于核对重跑的值，不是研究成果）：

- 会话目录 `runs/physical/bde490a9fe06-s<index>`；一致性标签 `physical`，438 个请求，2545 个候选，四个单元都遍间不变；跳过 120 个准入决策和 30 个菜单为空的决策；各序列的请求数为 110、133、84 和 111；每一遍有 4 个 `sequence_start` 事件和 4 个 `library_change` 事件；
- 主要对比：`prefetch` `asap` `block_wall_ns` `within_noise`；`prefetch` `asap` `event_path_ns` `outside_noise`；`prefetch` `paced` `event_latency_ns` `outside_noise`；`reuse` `asap` `block_wall_ns` `outside_noise`。这些来自玩具成本常数，下限为零，不说明任何设备的情况；
- 会话 0 和会话 1 的 `summary.json` 和 `summary.md` 逐字节相同。

上面的记录哈希不依赖物理模块；只有清单中的代码摘要依赖它们。

实时层没有参考值：它的数字是在一台机器上测得的，或根据在那里测得的表预测出来的，它们留在运行根目录下。

## 安全

- 代码唯一能启动的程序是固定版本的 Lean 可执行文件，有两种形式，都在 `rsi/verifier.py` 中，都使用 `shell=False`：
  - 每次检查一个新起进程，在 `LeanVerifier._run_lean` 中，命令参数固定（`lean --json -DmaxHeartbeats=<n> Check.lean`）；环境变量只有 `LEAN_PATH`（Windows 上另加 `SYSTEMROOT`），stdin 关闭；运行受墙钟超时和输出上限约束，另有 POSIX 上的内存、CPU 时间、进程数和文件大小限制（rlimit），或 Windows 上的内存、CPU 时间和进程数限制（作业对象）；
  - 阶段 `fixed_library_online` 的长驻常驻检查器，在 `LeanSessionChecker` 中，命令参数固定（`lean --run RsiChecker.lean maxHeartbeats=<n> Mathlib RsiLean.Common`），其中 `RsiChecker.lean` 是 `rsi/verifier.py` 中的脚本 `SESSION_CHECKER_SOURCE`，被写入一个它专用、只含这个脚本的工作目录；环境变量只有 `LEAN_PATH`（Windows 上另加 `SYSTEMROOT`）；它的 stdin 第一行携带一个每进程令牌，从不出现在命令参数中，每个回复都必须带上它；只有 SHA-256 在哈希许可清单上的检查文件才能到达它；每个请求都有来自会话记录的墙钟兜底、CPU 上限和回复上限，触及时进程被终止并重启；在 POSIX 上它受地址空间、进程数和文件大小限制（没有 CPU 时间 rlimit，因为它会在进程的整个生命期内累加），在 Windows 上它运行在一个只允许一个活动进程并带内存上限的作业对象中；
  - 每次启动前，可执行文件的 SHA-256 必须与工具链记录一致，记录中的每个库路径条目也都必须是已存在目录的绝对路径；`_run_lean` 还在每次启动前把 `LEAN_PATH` 下 `.olean` 文件树的摘要和 `fixtures/lean/RsiLean/Common.lean` 的 SHA-256 与记录比较，实时块则在开始和结束时比较；否则不启动 Lean，结果为 `infra_error`（可执行文件或库路径有问题时为 `toolchain_missing`，两个摘要不符时为 `env_changed`），或该块被拒绝。
- `run-arm` 的任何运行都不启动进程：`run-arm`、`replay`、`summarize`、`validate-manifest`、使用阶段 1 核验器的 `verify`、`physical`、`live wtable`、`live predict`、`live audit` 和 `live summarize` 都到不了 Lean。Lean 只在以下几处启动：`verify --verifier lean` 和实时 Lean 测试，它们需要工具链记录；`live table`、`live calibrate`、`live run` 和实时层的本地 Lean 测试，它们需要工具链记录和会话记录；以及 Lean 工作流的辅助脚本，其中 `check` 根据给定的 Lake 项目和可执行文件生成工具链记录，`session` 需要一份与 `check` 的报告中的记录一致的工具链记录（见「Lean 检查」）。
- 只有固定菜单文本能到达 Lean：`LeanVerifier.precheck` 要求 tactic 文本等于固定动作菜单对这些步骤的渲染，且每个槽位值都由目标命题重新推导；它拒绝宏步骤。常驻检查器用会话环境指纹做同样的预检，并且只接受在其哈希许可清单上的检查文件，所以到达它们的只有固定菜单所枚举的方案。词法过滤是这道绑定之后的第二层；它不是解析器，本身也不完备。它拒绝 `sorry`、`admit`、`axiom`、`native_decide` 等禁用词；作为独立单词的 `native` 和 `ofReduceNat`；运行繁饰器代码或伸出进程之外的 tactic（`by_elab`、`polyrith`、`bv_decide`、`bv_check`）；tactic 选项词 `config`、`disch` 和 `discharger`；单词 `says`（`X says Y` 会运行写在这个词之后的 tactic `Y`，而开头检查不看那里）；文本中任何位置的 Lean 命令关键字，例如 `def`、`theorem` 和 `end`；所有 `#`、`/-`、字符串或名字字面量、转义标识符和 `$`；以 `unsafe`、`run_`、`simproc` 或 `dsimproc` 开头的标识符；字符字面量；以及白名单之外的 tactic 开头。它在任何括号深度的每个 tactic 块中检查开头：把每个块在 `;`、`<;>`、`<|>` 和换行处切开，并在每个开始一个 case 分支的 `|` 之前切开；分支必须带有 `=>`，`=>` 之后的文本作为一段来检查。它不检查起始于一个没有打开 tactic 块的括号之内的行（项的续行）的第一个记号，也不检查一段中第一个记号之后、或分支的 `=>` 之后第一个记号之后的任何记号（项、引理列表、`at`、`with` 和 `using` 子句，以及除 `config`、`disch`、`discharger` 和单词 `native` 之外的选项名和选项值）；在那里只有禁用词、命令关键字、标识符和字符字面量这几项检查起作用。因此它无法判断，例如，`exact foo bar` 指的是什么。
- 代码从不执行模型生成的 shell，也从不对夹具或日志内容求值。除标准库外它不加载任何库，只有一个例外：`physical run --backend torch`、`live wtable`、`live calibrate` 和 `live run` 按固定名称导入可选库 `torch`、`transformers`、`tokenizers`、`safetensors` 和 `huggingface_hub`，且只在 `rsi/torch_backend.py` 的函数内部导入。模型按大小和 SHA-256 固定，只从 safetensors 文件读取，禁用远程代码，并设置离线开关；它只为固定菜单打分。本软件包自己的代码不使用网络；可选库含有网络客户端，本仓库不审计它们，所以只有无网络的主机或容器才能给出硬性保证。只有 Lean 工作流会下载东西，下载的内容列在 [SECURITY.md](SECURITY.md) 中。Lean 进程本身没有沙箱：它拥有启动它的账户的网络和文件访问权限。在这一点要紧的场合，请在无网络的主机或容器中运行它。Lean 工作流在托管的运行器上运行它，所用令牌只能读取仓库内容。
- `tests/test_workflows.py` 把两个工作流文件当作文本读取。它检查触发器、作业名和只读令牌；检查每个 action 都固定到一个 40 位十六进制的提交并注明其标签，且在两个文件中固定到同一个提交；检查 Lean 工作流在一个 40 位十六进制的提交处取得安装脚本，在运行之前用一个 64 位十六进制的 SHA-256 核对它，并且不含其他 `curl` 或 `wget` 命令；检查 Mathlib 按一个 40 位十六进制的提交固定、工具链按名称固定；检查常驻检查器步骤紧跟在直接编译之后，读取同一次运行的报告和工具链记录以及已提交的会话示例，并且 Lean 工作流的任何步骤都不能在某条命令失败之后通过；并检查测试工作流中没有 Lean 步骤。
- `tests/test_session_checker.py` 在不启动 Lean 的情况下检查：`rsi/verifier.py` 中的每个 `Popen` 都从 `lean_argv` 或 `lean_session_argv` 取得命令参数，第二种命令参数的确切形式，令牌进入 stdin 而不是命令参数，以及不在许可清单上的检查文件在发送任何内容之前就被拒绝。
- `tests/test_boundaries.py` 在每次测试运行时检查以下几点：
  - `subprocess` 只出现在 `rsi/verifier.py` 中；`ctypes` 的导入（两种写法）只出现在 `rsi/verifier.py`（用于 Windows 作业对象、它们的计量以及主机普查）和 `rsi/hostmem.py` 中，后者只能调用 `GetCurrentProcess` 和 `K32GetProcessMemoryInfo` 来读取自身进程的内存计数；
  - 可选库只在 `rsi/torch_backend.py` 中、在函数体内部导入，并且 `rsi/` 的每个模块在屏蔽这些库时都能导入；`rsi/` 中没有检查点加载调用、文本生成、聊天模板、hub 下载辅助函数、`device_map`、远程代码或 URL 字面量，设备传输只发生在后端的传输函数和放置函数中，物理模块不使用 `time.monotonic`，实时模块既不使用 `time.monotonic` 也不使用 `time.time_ns`，两组模块都不提及隐藏的夹具材料、`LeanVerifier`、`lean_argv` 或 `subprocess`（实时核心从命令行得到它的检查器和打分器）；
  - `rsi/` 中没有 `shell=True`、`os.system`、`os.popen`、`eval`、`exec`、`pickle`、socket、URL 客户端、`importlib`、`__import__` 或 numpy；
  - 路由器和宏提议器从不打开隐藏的夹具材料；除 `rsi/theorem.py` 和 `rsi/verifier.py` 外，每个模块只为其白名单内的用途申请隐藏材料的访问权；
  - 每个文本文件都是无 BOM 的 UTF-8，使用 LF 换行并以换行结尾，不含绝对本地路径，也不含构建过程注记。这些检查以及下面可选的拒用词表检查跳过 `.git/` 和 `.gitignore` 忽略的所有路径：任何深度的目录 `runs/`、`__pycache__/`、`build/`、`dist/`、`*.egg-info/`、`.venv/`、`venv/`、`.lake/`、`.idea/` 和 `.vscode/`（不会进入），任何深度的文件 `Thumbs.db`、`desktop.ini` 和 `.DS_Store`，以及本地配置 `configs/*.local.json`。一项测试保证这些跳过规则与 `.gitignore` 的条目双向一致。注记模式不区分大小写（两个标签词和那个缩写除外），包括：文档词 design、report、spec、specification、plan 或 brief 之一（可带复数 s），在同一行 40 个字符以内后接 section 或 `§`，再接一个数字；单词 design 后接一个数字；`§` 和一个数字后接 of the 和一个文档词；单词 review 或 fix 后接 round，或 security 后接 review；标签词 Owner 或 Spec 加冒号，出现在行首（前面可有空格和一串 `#`、`>`、`*`、`-` 或 `//`），或出现在一行中 `#` 或 `//` 之后；大写字母 P 和 R 连写成的完整单词，可带复数 s，或其后紧跟一个数字（只匹配大写）；单词 pull 或 merge，接空白（包括换行）或连字符，再接 request 或 requests（工作流的触发器名称用下划线连接 pull 和 request，不会匹配）；与时间或提交挂钩的状态：when、this、version、was 四个词连写，so 与 far 连写，for 与 now 连写，at 后接 the time of writing，as、of、this 后接 writing、version 或 commit，not 与 yet 之后的 run 或 ran（中间可有 been），夹在 not 与 yet 之间的 run，has、have 或 had 与 not 之后的 run（中间可有 yet），has、have 或 had 与 never 之后的 run、ran、built 或 compiled（中间可有 been），以及五个这类中文短语；以及关于测试所等待的代码的措辞：与 not 和 yet 连用的 implemented 或 generated，未就绪或缺失的 collaborator，以及以 when_implemented 或 when_available 结尾的测试名。存放这些模式的 `tests/test_boundaries.py` 不参与这项检查；
  - 可选地，被跳过的路径之外的文本文件和文件路径都不含一份放在仓库之外的拒用词表中的词。该检查读取环境变量 `RSI_LEAN_DENY_FILE` 指定的文件（每行一个词；忽略字节顺序标记）。匹配不区分大小写：只由字母、数字、`_` 和 `-` 组成的词，必须等于文本中的一个完整记号或记号的一部分。记号在以下位置切开：`_` 和 `-` 处；小写字母与其后的大写字母之间；一串大写字母中、后面跟着小写字母的那个大写字母之前（`HTTPServer` 切成 `HTTP` 和 `Server`）；以及字母与数字之间。这样的词从不按子串匹配；其他词在文本中任何位置出现都算匹配。失败时只报告文件、行号和词表文件中的行号；词表文件无法读取时，失败信息也不给出它的路径。未设置该变量时跳过这项检查。

完整列表和报告问题的方式见 [SECURITY.md](SECURITY.md)。

## 目录结构

- 顶层：`README.md`、`README.zh-CN.md`、`SECURITY.md`、`CITATION.cff`、`LICENSE`、`pyproject.toml`（没有依赖；可选依赖组 `torch`）、`.gitignore`（忽略 `runs/`、`__pycache__/`、构建输出 `build/`、`dist/` 和 `*.egg-info/`、虚拟环境 `.venv/` 和 `venv/`、Lake 构建目录 `.lake/`、编辑器文件夹 `.idea/` 和 `.vscode/`、系统文件 `Thumbs.db`、`desktop.ini` 和 `.DS_Store`，以及本地配置 `configs/*.local.json`）和 `.gitattributes`。
- `rsi/`：程序包。
  - `__init__.py` 和 `__main__.py`（`python -m rsi`）。
  - `schema.py`：数据契约。
  - `manifest.py`：冻结清单和摘要。
  - `events.py`：只追加日志、去重和可见性。
  - `theorem.py`：夹具、数据划分和污染检查。
  - `verifier.py`：阶段 1 核验器、固定版本 Lean 核验器、常驻检查器和主机普查。
  - `router.py`：A0–A3 臂，以及实时臂 A0–A2（策略版本 0.2.0）。
  - `proposer.py`：宏提议和准入门。
  - `resource.py`：成本、队列和资源计量。
  - `replay.py`：假时钟、模拟器和重放。
  - `metrics.py`：意向处理（intent-to-treat）和配对统计。
  - `cli.py`：各个入口。
  - `backend.py`：后端接口、原因码和工厂函数。
  - `executor.py`：布局执行器，两个后端共用一个实现。
  - `toy_backend.py`：假时钟上的玩具引擎。
  - `torch_backend.py`：torch 引擎、模型加载器和适配器（唯一导入可选库的模块）。
  - `modelpin.py`：本地模型固定文件及其检查。
  - `hostmem.py`：自身进程的内存计数。
  - `workload.py`：请求、提示、记号和精确选择。
  - `physical.py`：物理配置、调度、驱动器和会话。
  - `physmetrics.py`：一致性、对比、必需指标、汇总和比较。
  - `liveproto.py`：实时工作者之间交换的类型（检查请求与结果、打分请求与打分、预算）及其协议。
  - `grammar.py`：固定菜单的语法、一道题的方案、引擎的排除，以及把一次拒绝归咎于某一步的规则。
  - `scorer.py`：冻结打分器的提示、打分表，以及基于 torch 后端或基于打分表的打分器。
  - `live.py`：真实时钟或虚拟时钟上的实时核心、块和日程。
  - `pilot.py`：检查文件、判定表和门槛 G1、打分表和门槛 G2、校准、预算、估计、预测、日程规模和审计。
  - `livemetrics.py`：结果、合并簇、分离规则、A/A 底线、固定历史诊断和实时汇总。
  - `livereplay.py`：实时块的重放（不变量 I1–I16）。
- `configs/`：
  - `stage1.json`：A0–A3 共用的冻结配置；
  - `stage1_tight.json`：同一配置，迟到宽限改为 10 毫秒，并在到达后 91 毫秒取消；
  - `arrivals/stage1_sequences.json`：冻结的到达清单，4 个序列，每个序列 30 次到达（除 4 道开发集题之外的每道题）；
  - `lean_toolchain.example.json`：工具链记录的模板，其中是占位符；
  - `physical.json`：物理命令的已提交配置（负载、单元、调度、节拍、执行、预算、分析，以及玩具后端的成本常数）；
  - `model.example.json`：本地模型固定文件的模板，其中是占位符；
  - `stage3.json`：阶段 `fixed_library_online` 的配置，只含规则（序列、种子集、日程、臂、语法、模型、核验、校准、预算规则、路由器、预测、指标、守卫）；
  - `lean_session.example.json`：会话记录的示例，不含路径。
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
  - 物理层：`test_backend.py`、`test_executor.py`、`test_toy_backend.py`、`test_torch_backend.py`、`test_modelpin.py`、`test_hostmem.py`、`test_workload.py`、`test_layout.py`、`test_physical_config.py`、`test_physical_schedule.py`、`test_physical_records.py`、`test_physical_session.py`、`test_physmetrics.py`、`test_cli_physical.py` 和 `test_docs_physical.py`；
  - 实时层：`test_liveproto.py`、`test_grammar.py`、`test_session_checker.py`、`test_scorer.py`、`test_router_live.py`、`test_live_core.py`、`test_pilot.py`、`test_predict.py`、`test_livemetrics.py`、`test_livereplay.py`、`test_cli_live.py`、`test_acceptance_live.py`、`test_stage3_config.py` 和 `test_docs_live.py`，都不需要 Lean 或模型；以及 `test_live_local.py`，其中的测试只在有真实 Lean 或真实设备时运行；
  - `test_lean_fixture_check.py`（Lean 工作流的辅助脚本，在一个合成的 Lake 项目上测试）和 `test_workflows.py`（两个工作流文件）；
  - 共用的合成辅助文件：`replay_fakes.py`、`d_fakes.py`、`physical_fakes.py`、`executor_faults.py`、`torch_doubles.py`、`live_fakes.py`、`session_fakes.py` 和 `__init__.py`。
- `docs/architecture.md`：需求到代码的对照表，列出各项设计选择及其理由，以及每一项未实现的内容（英文）。
- `docs/experiment_contract.json`：实验契约（阶段、事件类型和排序规则、清单键、必需指标、各臂、主对比、禁止性结论和初始验收检查）。
- `.github/workflows/tests.yml`：测试工作流，触发器为 `push`、`pull_request` 和 `workflow_dispatch`。它运行测试套件，在已提交的夹具上运行五个阶段 1 入口，逐字节比较各次重复的记录文件，运行物理命令的两个玩具会话并逐字节比较它们，运行 `physical compare`，并检查生成器能复现已提交的文件。它既不安装也不启动 Lean，也不安装任何可选库。
- `.github/workflows/lean.yml` 和 `.github/scripts/lean_fixture_check.py`：Lean 工作流及其辅助脚本，后者有子命令 `prepare`、`check` 和 `session`（见「Lean 检查」）。

## 问题

请提交 GitHub issue。

## 许可证

MIT，见 [LICENSE](LICENSE)。版权人以集体名义署为 "The rsi-lean authors"。
