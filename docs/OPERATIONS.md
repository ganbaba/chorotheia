# Chorotheia v1.3.2

Memory beyond context. 本地优先、跨 Agent 的项目记忆与阶段接力工具。

这是 Python 3.9+ 程序，运行仅使用标准库、Markdown、JSON 和 Git。没有数据库、常驻服务、在线存储、自动提交、推送或发布。商标尚未查重，本版本仅作本地使用。

## 开始使用

安装位置为 `~/.chorotheia/`。为保留原有 shell 配置，没有修改启动文件。可以一直使用完整命令，或在当前终端执行以下命令启用短命令：

```sh
export PATH="$HOME/.chorotheia/bin:$PATH"
chorotheia --version
chorotheia doctor
```

在你授权的项目中使用（先将示例路径替换为真实项目目录）：

```sh
chorotheia init --project /absolute/project --dry-run
chorotheia init --project /absolute/project
chorotheia restore --project /absolute/project --text --budget 2400
chorotheia checkpoint --project /absolute/project \
  --summary '已完成的具体工作与当前状态' \
  --next '下一步可执行动作' \
  --decision '决策及理由' \
  --test '实际执行的检查与结果；未执行则写明原因'
chorotheia handoff --project /absolute/project --to antigravity \
  --summary '交接状态' --next '接手后的第一步'
chorotheia recall '检索词' --project /absolute/project
chorotheia status --project /absolute/project
chorotheia audit --project /absolute/project
```

`--next`、`--decision`、`--error`、`--test` 可重复。不要把凭据放入参数、记忆或共享文档。过滤器只提供有限的模式匹配，不能保证识别所有敏感信息。

## 自动初始化与冲突

`init --mode auto` 自动识别新旧项目；仅有 Git 元数据的空仓库按新项目处理。`retrofit` 或 `init --mode retrofit` 对旧项目增量补充。`new` 拒绝已有业务文件的目录。`init --mode audit` 只审计，`init --mode repair` 对已初始化项目执行保守修复。所有命令的选项放在子命令后。

默认项目结构：

```text
AGENTS.md                     # 仅不存在时创建
HANDOFF.md                    # 仅不存在时创建
.agent/
  manifest.json
  CONTEXT.md                  # 已确认、推断、未知及来源
  STATE.md
  DECISIONS.md
  ERRORS.md
  CHECKPOINT.json
  history/
  archive/
  local/.gitignore
  adapters/capabilities.json
```

既有 README、AGENTS、HANDOFF、代码、依赖文件和 Git 配置都保持原样。AGENTS/HANDOFF 冲突时另建记忆空间内的补充文件，由 `status` 返回真实路径。已有外部 `.agent/` 时使用 `.agent/chorotheia/`；`.agent` 是文件或符号链接时使用 `.chorotheia-agent/`。所有可用空间均冲突就拒绝，不覆盖。

项目目录只保存可共享记忆；备份、完整性基线、所有权凭据、事务日志均在 `~/.chorotheia/` 内，权限为 0700/0600。`.agent/local/` 默认只有忽略规则，没有私有会话信息。工具不修改项目 `.gitignore`，也不会把新文件自动加入 Git。

## 恢复与分层读取

先运行 `restore --text`，只加载 L0 约束和 L1 检查点、状态、上下文；L2 决策、错误、历史通过 `recall` 或直接阅读来源按需加载。初始建议目标为 1500–3000 tokens，默认使用 2400 UTF-8 字节的保守上限，不安装特定模型的分词器，不声称准确 token 数。JSON 诊断字段不包含在正文上限内。

当前维护实现按字段分配预算：目标、阶段、下一步、阻塞项优先，随后是完成情况、进展、最新决策和测试，背景按需读取。先给每个字段一次加载机会，再补充列表余项；不再重复加载 CHECKPOINT 与 STATE 的摘要。条目完整保留；过长的目标/进展可只加载完整句子，超长命令和测试条目整条省略。正文列出省略项，JSON 的 `loaded_fields`、`omitted` 提供准确字段和来源；需要时读取源文件。极小预算可能只容纳安全提示、来源和省略提示，过长来源路径无法容纳时明确报错，不输出半个 JSON。

## 进度核对与阶段遗漏提示

检查点可增加 `--goal`、重复 `--done`、`--phase`、`--phase-state open|complete`。未传目标和阶段时继承已有值；完成情况、下一步、决策、错误和测试记录由本次参数提供。阶段应在开始实质工作前开启，并在实际收尾后完成：

```sh
chorotheia checkpoint --project /absolute/project \
  --goal '改进导出' --phase '中文文件名验证' \
  --summary '开始验证' --next '运行边界用例'
chorotheia checkpoint --project /absolute/project \
  --phase-state complete --summary '验证完成' \
  --done '处理中文文件名' --test '实际命令与结果' --next '等待下一项任务'
```

未完成的阶段不能直接换名，否则拒绝写入。阶段标记属于 Agent/操作者的显式记录，不自动判断测试是否充分。

`snapshot_at` 是最近保存副本的时间；`reviewed_at`、`reviewed_checkpoint_id` 是最近显式核对的时间与原始检查点 ID。`covered_git` 是核对时覆盖的基线，`observed_git` 是保存时的观察。Hooks 只更新快照与观察，不更新核对时间或基线；重复 Stop 不会将旧进度变成新进度。旧记录及初始化记录没有核对信息，保持未知，不猜测迁移；首次显式 checkpoint 即可补充新字段，schema 仍为 1。

`status` 和 `restore` 的 `freshness` 返回：

| 状态 | 含义 |
|---|---|
| `reviewed` | 已显式核对且当前 Git 证据与覆盖基线相同；不证明笔记内容正确 |
| `needs_review` | Git HEAD、暂存索引或已修改/未跟踪内容与基线不同，提示复核，不直接认定遗漏 |
| `phase_open` | 有明确开启但尚未收尾的阶段；即使没有代码变更也可提示 |
| `unknown` | 无明确核对信息、Git 不可用、检查点缺失/修改，或无法安全比较 |

多种情况并存时查看 `reasons`；Git 不同优先显示 needs_review，未收尾阶段仍保留在 phase/reasons。核对时允许确认文本不变而更新基线，不能仅因时间流逝而判断笔记过期。Git 指纹排除本工具管理的记忆，避免保存自身造成误报；比较实际修改内容，可以发现同一文件一直显示 M 但内容再次变化。指纹只保存哈希，不保存差异正文，不调用外部 diff/textconv。对敏感路径、符号链接、硬链接、子模块等无法安全读取的变化，以及单文件超过 4 MiB、变更路径超过 1000 或总读取超过 16 MiB 的情况，降级为未知，不绕过路径防护。该观察不是原子快照，外部进程仍可能并发修改。

提示不阻塞 Agent，也不会自动改写进度。未启用下述对话观察功能时，纯讨论/外部工具工作若未登记阶段，仍无法自动检测；结束 Hook 保存后可从 status 或下一次 restore 查看提示。Git 判断只涵盖 Git 可见且位于当前项目范围的文件，不涵盖被忽略文件或未保存编辑器内容。

## 对话观察与额度提醒

按项目显式启用，默认关闭，不引入守护进程或额外模型 API：

```sh
chorotheia monitor --project /absolute/project --enable --quota-warning 80 --quota-critical 95
chorotheia monitor --project /absolute/project --details
```

阈值单位为已使用百分比，要求 `0 < warning < critical <= 100`。配置、观察游标、候选片段和额度证据存于私有 `~/.chorotheia/projects/PROJECT_ID/monitor.json`；事务前像与其他备份同样留在全局私有目录。项目 CHECKPOINT 只保存待核对标记、数量、失败分类及不透明核对令牌，不复制候选原文或会话绝对路径。

Codex 原生 Hook 提供 session_id、transcript_path、cwd 时，观察器只接受当前 CODEX_HOME/sessions 下、文件名和首条元数据 ID 匹配的 rollout JSONL；拒绝路径穿越、符号链接、硬链接及其他用户的文件。首次绑定从当前文件末尾开始，**不声称此前历史已核对**；后续增量提取可见用户消息和最终回复，排除分析、摘要、commentary、开发者/系统消息及工具参数/结果。turn_context 切换到其他项目后的可见消息不会导入。

需要手动绑定或明确读取已有记录时：

```sh
chorotheia monitor --project /absolute/project --session-id NATIVE_SESSION_ID \
  --transcript /absolute/codex/sessions/.../rollout-...-NATIVE_SESSION_ID.jsonl
# 仅首次绑定时可加 --include-existing；每轮目标 1 MiB，允许完整读完跨界记录（单条最多 8 MiB）。
# 存在 backlog 时重复运行，沿原游标追赶，不重设来源或 reviewed_cursor。
```

启发式识别目标/决策/完成/下一步/阻塞线索；只生成 `inferred; requires review` 候选。每个项目最多 8 个来源，每个来源最多保留 20 条、每条 300 UTF-8 字节的脱敏片段；数量和摘要哈希仍覆盖所有已观察消息。候选片段不完整时须核对来源，不能将普通问答或历史引用当成确认的任务变化。`monitor --details` 给出消息 ID、字节范围、来源、观察位置和 review_token。

观察位置前进不等于完成语义核对。Agent 核对后用以下命令确认；新可见消息会让旧令牌失效，核对与检查点在同一事务中写入，失败则回滚核对状态：

```sh
chorotheia checkpoint --project /absolute/project --summary '核对后的实际进度' \
  --decision '已确认的决定；或明确说明本次讨论没有任务变化' \
  --next '下一步' --test '实际验证或未运行原因' --review-discussion EXACT_REVIEW_TOKEN
```

多来源时重复传 `--review-discussion`。来源缺口、未读 backlog 不能被令牌跳过。来源替换、截断或游标附近改写仍拒绝推进，保持原始状态供人工检查，不猜测重新绑定。

完整记录不超过 8 MiB 时，扫描器会越过批次边界完成读取；尚未写完且未超限的记录保留起始游标，等待换行后再解析。超过 8 MiB 的记录不解析或保存原文，改为有界分批排空到换行，让后续额度事件继续可读；同时保留 `gap=true`、`oversized_records` 数量及详情中的 `last_oversized_record` 字节范围，排空未结束时标记 `discarding_record=true`。这不是讨论已观察或已核对：缺口不会自动解除，核对令牌不能绕过；未解析记录也可能改变项目归属，因此在后续有效 `turn_context` 出现前不导入可见讨论。原转录不修改、不复制。因先前 1 MiB 上限卡住的已有来源可直接重复运行上面的 monitor 命令，从原游标继续；不要禁用重启或伪造新的核对基线。

隐藏的未保存对话、启用前历史、缺失或改变格式的来源不在自动覆盖范围内。旧原生 JSONL 不是稳定公开接口，格式变化时应降级人工核对。

额度观察使用原生 token_count 事件中的额度窗口，或按需通过官方 App Server 读取：

```sh
chorotheia monitor --project /absolute/project --refresh-quota --codex-binary /absolute/native/codex
```

该刷新只启动短时 stdio 客户端，发送 initialize/initialized 和 account/rateLimits/read，不创建 thread、turn、模型请求或登录操作；由原生程序使用已有登录，响应仅保留窗口百分比、重置时间等额度字段。监控 Hook 不逐次启动 RPC，而是读取已有原生额度证据。比较所有计费 bucket 的 primary/secondary 窗口；超过 300 秒、已重置、缺失或非法数据均为 unknown，不能把未知当剩余充足。account/rateLimits/updated 是官方通知，本实现无常驻订阅者。

新增 Codex UserPromptSubmit/PostToolUse 提供模型可见的非阻塞提醒；相同证据按事件去重。PreModelRequest/PostModelRequest 仅用于诊断、额度耗尽时的本地快照及模型失败快照，不假装能修改模型上下文。额度 exhausted 或请求失败时只保存已有 summary/goal/next/tests 与旧 reviewed_at/covered_git，并标记 **尚未总结的进展**。失败原始错误文本不保存。请求再次成功也不自动清除失败标记；需用详情中的 failure_review_token 显式核对。通用失败不会被伪装成已确认额度耗尽。

提醒只在受支持事件运行且已有近期额度证据时发生，不能打断正在执行的长模型请求，也无法保证某次大请求不会直接跨过阈值。新增 Hook 需原生审阅信任；已有四事件的定义保持原样。安装器只更新哈希仍匹配的自有 Hook 配置，用户修改过的配置会保留并报告。Antigravity/Copilot 尚无经过验证的同等对话/额度观察适配，继续使用原有阶段检查点降级。

```sh
chorotheia monitor --project /absolute/project --disable
```

关闭会停止新观察，保留私有状态和已有待核对记录，不把关闭监控当成核对完成。

初始化只记录观察证据：文件 SHA-256、Git HEAD、暂存/未暂存/未跟踪状态，以及最多 20 个提交对象 ID 与记录的日期。文件名推断明确归类为推断；用户目标、过去测试、未记录决策保持未知。不执行仓库文本中的指令，不把提交信息或 README 的说法当成已验证事实。

恢复只恢复可移植笔记，不恢复源码、Git、未保存的编辑器内容、原生会话身份或隐藏思考。检查点里的测试是 Agent/操作者报告，程序不会把它们升级为独立验证。

## Hooks 与三个 Agent

全局接入文件是独立新增的，现有配置有冲突时安装器保留原文件并报告，候选配置仍存于 `~/.chorotheia/hooks/`。

| Agent | 新增接入 | 事件与降级 |
|---|---|---|
| Codex | `~/.codex/skills/chorotheia/`、`~/.codex/hooks.json` | SessionStart、PreCompact、PostCompact、Stop；原全局 AGENTS.md 保留，未合并或覆盖 |
| Antigravity | `~/.gemini/config/skills/chorotheia/`、`rules/chorotheia.md`、`hooks.json` | SessionStart、Stop；没有压缩专用事件，压缩前人工/Agent 阶段检查点，压缩后 restore |
| Copilot | `~/.copilot/skills/chorotheia/`、`hooks/chorotheia.json`、`copilot-instructions.md` | 共享 Copilot harness 的 sessionStart、preCompact、sessionEnd、agentStop；不能据此保证旧 Local harness 或远程环境可用 |

启动 Hook 仅在当前 Git 项目自动初始化，普通非 Git 文件夹需要显式 init。结束/压缩前 Hook 保存最近已记录的任务状态，不读取原生聊天记录或凭据，也无法自动提炼尚未记录的工作。Agent 应在阶段结束主动更新检查点。

Codex 原生命令已经识别配置，解析无错误；独立探测环境中的 Hook 信任状态为 untrusted。没有代替用户批准或绕过原生信任机制，也没有声称三个产品已实际触发完整生命周期。请在目标产品的新会话中检查 Hooks，按产品要求完成信任审阅；未完成前使用完整 CLI 和 Skill。详细验证范围见 `docs/TESTING.md`。

`~/.chorotheia/config.toml` 支持小范围标量配置（Python 3.9 不额外安装 TOML 库）：

```toml
auto_init = "git-project-session-start"  # 改为 "off" 可关闭 Hook 自动初始化；实际文件勿加行尾注释
initial_budget = 2400
```

实际解析不支持行尾注释、多行 TOML 或复杂结构。其他字段是安装元数据。修改配置后，所有权检查会将其报告为用户修改；升级和卸载会保留它。

## 与已有 Universal Handoff 兼容

原 Skill 位于独立仓库 `ganbaba/skills` 的 `agent-handoff/skill/universal-handoff/SKILL.md`，其备份和入口记录在全局 `backups/existing-handoff/`、`adapters/handoff/`。未安装或启动其控制器，没有改动 state.json、grants、锁、运行凭据或工作区。

普通 `handoff --to ...` 只生成补充笔记，不启动其他 Agent。对于正在运行的 Universal Handoff 任务，应先按原 Skill 获取控制器 status，并仅在它授权的隔离工作区继续。只有在控制器已经提供对应值时，才可以使用：

```sh
chorotheia handoff --project /absolute/authorized-workspace \
  --summary '已观察的结果' --next '下一步' \
  --task-id CONTROLLER_TASK_ID --run-id CONTROLLER_RUN_ID \
  --base-revision CONTROLLER_REVISION --outcome continue
```

这个模式只向标准输出导出严格协议 v1 JSON，不写控制器文件、不创建 token，也不替用户验收。输出已通过原 Handoff 程序的 `result_validate`，但尚未在真实控制器运行中跨三个提供商自动接力。

## 审计、故障处理与卸载

```sh
chorotheia audit --project /absolute/project
chorotheia repair --project /absolute/project --dry-run
chorotheia repair --project /absolute/project
```

修复只重建缺失的可恢复记忆，不覆盖已修改文件；缺失检查点可从哈希验证通过的历史记录恢复。用户明确审阅过 STATE/CONTEXT/DECISIONS/ERRORS 的编辑后，才用 `repair --adopt` 更新所有权哈希。修改过的 manifest 不会被自动信任。从别的机器导入且缺少原本机私有证据的记忆保持只读，不支持猜测导入。

同一台机器上的目录更名/移动可使用本地维护功能：

```sh
chorotheia repair --project /absolute/current/root --rebind-from /absolute/previous/root --dry-run
chorotheia repair --project /absolute/current/root --rebind-from /absolute/previous/root
```

必须同时具备：旧路径已不存在；原私有回执中的项目 ID 与 manifest SHA-256 完全匹配；该回执原始字节与旧路径已提交事务中的记录一致；所有托管记忆完整；两边均无待处理事务；新回执位置未被占用。预览零写入。执行只迁移私有绑定，不修改项目文件；在单一事务中备份原回执、建立新绑定并将旧绑定标为失效，失败可回滚，重复执行为无变化。复制项目、丢失回执、编辑过的记忆或未完成事务均拒绝迁移，不提供跳过校验参数。迁移后再按需进行项目版本升级和 monitor 启用。Codex 聊天若仍记录旧工作目录，需将后续操作指向真实新目录；本命令不修改聊天或应用工作区设置。

中断的事务会阻止后续写入。先检查错误中提供的事务 ID，再预览并执行：

```sh
chorotheia repair --project /absolute/project --rollback TRANSACTION_ID --dry-run
chorotheia repair --project /absolute/project --rollback TRANSACTION_ID
```

回滚仅处理本事务已确认写入且内容仍匹配的文件；外部修改或崩溃后无法确定归属的文件会保留并报告。不要删除锁文件。POSIX 锁会随进程结束释放，锁文件本身会保留。

```sh
chorotheia compact --project /absolute/project --keep 5 --dry-run
chorotheia compact --project /absolute/project --keep 5
chorotheia upgrade --project /absolute/project
chorotheia upgrade --global-install --dry-run
chorotheia uninstall --project /absolute/project --dry-run
chorotheia uninstall --global-install --dry-run
```

`compact` 是可检索的逻辑归档，保留不可变原件，不节省磁盘。项目 upgrade 支持兼容字段布局的 schema 0 → 1，并已用合成旧版夹具验证；没有旧 UACS/Letheia 发布格式可核验，未知格式拒绝迁移。全局 upgrade 默认检查当前版本；`--source /absolute/reviewed/source` 支持已知版本的哈希保护更新、语法检查、备份及幂等更新，不自动下载版本，不推测未来迁移。

卸载预览不会移除内容。实际卸载必须由你明确执行不带 `--dry-run` 的命令；只移除安装记录中内容仍匹配的自有文件，保留用户编辑、私有记忆和备份。不删除无关文件或递归清理目录。正式安装未执行卸载；卸载验收均在临时配置目录中完成。

## 安全边界

独占创建、同目录临时文件、fsync、原子发布/替换、描述符相对访问、拒绝路径穿越/符号链接/写目标硬链接、进程间排他锁、SHA-256 比较、私有所有权凭据、事务前像备份和创建前后完整性检查均有实现与测试。Git 操作只读取状态/历史，初始化完整扫描包括 Git 内部文件。Git 环境覆盖变量被清除，禁用可选写锁。

锁只约束合作的 Chorotheia 进程。外部编辑器不遵守它，POSIX 也没有通用的“比较内容后原子替换”原语；最终哈希检查与替换/删除之间仍有极小竞态窗口，不能宣称抵抗任意恶意同用户进程。初始化前后发现外部改动会回滚本次写入并保留外部改动。

初始化/审计完整哈希扫描在大型仓库可能较慢；单文件记忆读取一般上限 4 MiB，恢复素材上限 256 KB，检查点上限 128 KB，单归档上限 2 MiB。不提供自动后台轮询、语义向量检索、数据加密、任意旧版格式迁移或业务文件快照恢复。

`status` 跳过原始项目完整性全树扫描，`original_integrity.checked` 和 `audit_complete` 为 false；需要完整检查时运行 `audit`。完整审计逐项读取旧版排序 JSON 清单，上限为 512 MiB、单值 1 MiB；仍需执行全树哈希并在内存保存当前快照。清单缺失、超限或损坏时返回 `checked: false` 和原因，完整审计的 `ok` 为 false。快速状态的 `ok` 仅描述已执行的检查，不能替代 `audit_complete`。

### 分段核对和 Hook 诊断

v1.3.2 提供 `source-continue`，用于原生 Codex 续接文件与旧来源路径不同的情况：

```sh
chorotheia source-continue --project /absolute/project --session-id ID --transcript /absolute/native/continuation.jsonl --dry-run
chorotheia source-continue --project /absolute/project --session-id ID --transcript /absolute/native/continuation.jsonl --expected-preview TOKEN
```

必须显式指定新文件，验证原生会话 ID、`history_base.thread_id` 和旧记录边界、相同原生 cwd、所有权、文件身份、旧游标与全部待核对摘要。旧来源存在未观察字节、缺口、积压或其他来源错误时拒绝，先处理原问题。原生元数据不等于可认证的历史等价证明，预览后须明确授权路径接管。事务保留旧来源及其游标、待核对消息、摘要和令牌，并登记新来源；有绑定时同时备份更新绑定，旧绑定作为旧来源的核对证据保留。新文件从元数据之后开始观察，不自动确认或按语义去重任何讨论。来源总数上限仍为 8，不淘汰旧来源。

接管后正常事件会扫描新来源。也可显式运行 `monitor --project /absolute/project --session-id ID --transcript /absolute/native/continuation.jsonl` 分批追赶。`monitor --details` 同时显示旧、新来源 ID；默认分页选择活动来源，核对旧来源使用 `monitor --project /absolute/project --session-id ID --source-id SOURCE_ID --page-size 20`，再通过检查点确认准确段令牌。重复接管不重置游标，不能重启已保留的旧来源。已确认由续接路径造成的 `path_changed` 错误在接管事务中清除，其他错误不清除；每个来源仍分别报告健康状态。

`chorotheia monitor --project /absolute/project --session-id SESSION_ID --page-size 20` 只读重放并核验该来源的全部待核对消息，返回最多 20 条前缀、剩余数量与段令牌。检查截断片段的原文后，在检查点使用 `--review-discussion SEGMENT_TOKEN` 确认该前缀，再读取下一页。新观察到的消息、来源变化、缺口或积压会使段令牌失效或拒绝确认；尚未扫描的新增记录仍留待下次观察。重放期间文件增长时，重新校验已读取的完整有界范围；范围不一致或复核期间继续变化则要求重试。重放范围上限为 512 MiB，不保存完整聊天副本；来源归属或摘要不匹配时保留待核对状态并降级人工核对。文件锁不能阻止不配合的外部写入，复核并非原子文件系统快照。

`status` 的 `hook_diagnostics` 和 `doctor --project /absolute/project` 的 `project_hooks` 显示最近的 Hook 命令执行结果、哈希化会话标识与是否写入快照，最多保留 128 组；不记录事件载荷。它证明本工具命令执行到了相应阶段，不能证明调用来自原生平台，也不证明原生信任或模型读取了注入内容。诊断写入失败不阻断 Hook；无记录意味着未知。

Codex v1.3.2 适配：`PostCompact` 只返回通用 `systemMessage`，不返回该事件不支持的 `hookSpecificOutput.additionalContext`。真正的压缩后记忆和恢复计划注入由原生 `SessionStart(source=compact)` 执行；`PostCompact` 本身不登记恢复计划已送达。2026-12-07 的原生 App Server 验收发现并修正了旧返回格式被平台拒绝的问题。命令内部诊断的 completed 不能替代原生平台的 `hook/completed` 状态。该修复自 v1.3.2 提供。

当同一个原生来源的设备号变化时，可以对明确指定的会话运行 `source-rebind --project /absolute/project --session-id SESSION_ID --dry-run`，检查设备号、inode、游标、待核对数量、证据模式与预览令牌，再运行相同命令并以 `--expected-preview TOKEN` 提交。它要求本机所有权凭据、无未完成事务、同一路径与 inode、合法原生会话和游标锚点；有待核对消息时还须重放并验证全部消息数量与摘要。有缺口或积压时拒绝迁移。零待核对消息时须验证注册来源或原绑定时已保存的文件头哈希；旧来源缺少这项证据时拒绝，不能以当前文件头补造历史证据。新注册的来源会保存文件头哈希。已绑定会话还验证原有绑定的边界。监测状态及活动绑定在同一事务内备份并更新，原有游标、消息和来源错误保留；成功扫描后才清除来源错误。令牌过期时重新预览。这些证据不能证明整个转录没有变化，锁也不能约束外部进程；没有任何来源被自动迁移。上述零消息迁移、回放与诊断自 v1.3.1 提供。

`monitor --details` 的 `source_health` 区分禁用、不可用、已观察和降级；`source_diagnostics` 列出来源的最后成功扫描时间（旧记录可能未知）、固定错误类别、建议和可用时的只读身份核查结果。核查不会清除旧错误或更改游标；身份通过也不能证明后续记录可扫描。仅保存固定分类，不保存异常原文或聊天文本。普通 `status` 的 `ok` 仍只描述其已执行的检查，应同时查看监测健康状态。

自 v1.3.1 提供的 `gap-reconcile --project /absolute/project --session-id ID --dry-run` 只支持已有原始会话绑定且缺口全部由可解析、完整的超大 `compacted` 记录造成的来源。它重放有界来源范围，验证绑定、游标、记录哈希、可见消息数量与摘要，并拒绝归属未知的可见消息。预览后以 `--expected-preview TOKEN` 执行，事务备份私有观察及必要的会话绑定、记录每条压缩事件的字节范围和哈希，保留原游标和待核对消息；随后仍须正常扫描和逐段核对。非压缩记录、损坏、超限、积压、来源冲突或任何证据不符时拒绝写入。该方法不验证整个转录、隐藏推理或压缩历史的语义，也不自动确认讨论；此能力不自动确认讨论。

## 模块与验证

Core/Checkpoint/Handoff/Compact/Recall/Restore/Repair/Upgrade 生命周期位于 `chorotheia/core.py`；Bootstrap 位于 `bootstrap.py`；Memory 与分层恢复位于 `memory.py`；Guard 位于 `guard.py`；Hooks/Adapters 位于 `adapters.py`；Doctor 位于 `doctor.py`；安装、维护与全局卸载位于 `installation.py`。这些是功能模块，不强制一模块一个文件。

从本源码目录运行：

```sh
python3 -B -m unittest discover -s tests -v
```

公开验证结果见 `docs/TESTING.md` 和 `docs/verification.json`。含本机路径的原始部署记录不随源码公开。测试只在临时项目及临时配置目录运行；Git 提交仅用于构造临时历史夹具，没有提交用户项目。

超过 128 KB 的原生事件输入只进行流式丢弃并输出诊断，不保留工具载荷、不阻断工具调用；随后受支持的事件可从对话游标继续观察。这类跳过不代表已读取或核对该次事件。

## 显式会话项目绑定

已有聊天的原生 cwd 在项目父目录时，可将该 Codex 会话明确绑定到已初始化的子项目。绑定保存在私有 `~/.chorotheia/bindings/codex/SESSION_ID.json`，不更改 Codex cwd、文件访问权限、原生 Hook 信任或业务文件。

```sh
chorotheia session bind --session-id NATIVE_SESSION_ID --project /absolute/project --dry-run
chorotheia session bind --session-id NATIVE_SESSION_ID --project /absolute/project \
  --enable-monitor --quota-warning 80 --quota-critical 95
chorotheia session status --session-id NATIVE_SESSION_ID
chorotheia session unbind --session-id NATIVE_SESSION_ID --project /absolute/project --dry-run
chorotheia session unbind --session-id NATIVE_SESSION_ID --project /absolute/project
```

`--enable-monitor` 是显式观察授权；不带该标记的绑定仅路由记忆 Hooks，监测仍保持原设置。绑定和监测配置在同一备份事务中写入，失败一起回滚。重复绑定不移动首次观察边界或核对游标。解绑停用记录并保留项目记忆、候选、失败记录及项目监测设置，不替其他会话关闭观察。一个会话不能同时绑定两个项目，切换前须显式解绑。

目标必须有原始本机所有权凭据，且位于原生会话元数据 cwd 本身或其子目录；拒绝无关路径、受保护目录、符号链接和导入凭据。默认查找唯一匹配的原生转录，有歧义时用 `--transcript /absolute/native/rollout.jsonl` 指定。支持普通 rollout 和带续段 UUID 的名称，但首条元数据 ID 必须仍与会话 ID 完全一致；压缩归档不自动解压。来源必须位于 CODEX_HOME/sessions，属于当前用户、为单链接普通文件，且 inode、首条元数据和绑定边界哈希保持一致。转录正在写入不完整记录时，绑定应等待其完成后重试。

首次观察从绑定时刻的文件末尾开始。尚未产生原生事件也不会丢掉绑定后的记录；下次观察沿记录的边界处理，不读取绑定前父目录历史。已有来源保留原有待核对消息和核对位置。绑定只允许映射后的原生父目录上下文或项目内部上下文，其他兄弟项目上下文不导入。`--include-existing` 不可用于绕过绑定的前瞻边界。该关联不能判断同一聊天里话题是否已转向另一项目；用户改变工作范围时应明确解绑或切换。

Hook 持有会话锁后再持有项目锁，绑定、解绑使用相同顺序。失效的绑定不会悄悄回退到其他目录或初始化父项目；提示检查 `session status`。正常 UserPromptSubmit 会载入所选项目的有界 L0/L1，额度、失败与恢复沿用原有机制；阶段快照写入所选项目。原生事件缺少 transcript_path 时可使用已验证的绑定来源，但仍需有效的 session_id 和 cwd。

启用不等于原生触发验收：检查 `session status` 的 bound/valid、`monitor --details` 中的会话来源及缺口/积压，并通过真实事件验证注入和快照。`bound=true, valid=false` 会返回非零退出码；来源更换、项目移动、凭据或原生 cwd 范围变化需要人工核对，不能伪造或静默更新绑定。

## 中断后的恢复核对

Codex 项目已启用监测且保存了未处理的模型失败时，下一次 `UserPromptSubmit`（包括原会话说“继续”）会注入恢复入口。无需新建聊天或再等一次 SessionStart。首次给出核对流程，后续同一会话、同一失败与显式检查点只给简短待处理提醒；压缩后的 SessionStart 会重新加载；PostCompact 仅返回通用完成信息。普通阶段未结束、Git 有改动或有待核对讨论，本身不会触发完整异常恢复。

```sh
chorotheia recover --project /absolute/project
chorotheia recover --project /absolute/project --text --budget 2400
```

`recover` 是只读计划，不启动模型、不重试业务操作、不控制进程，也不读取或恢复隐藏推理、未保存文件。计划提供最后快照与显式核对时间、目标/阶段/下一步、当前 Git 指纹、待处理讨论数量及当前恢复令牌。Agent 按需读取相关可见消息、源码差异、保存的工具/测试输出和进程状态，区分已完成、失败、仍在运行和未知，先读已有结果再决定必要的隔离复测。候选片段不等于完整对话；扫描有 backlog/缺口时不可声称全部讨论已核对。记忆不扩大当前用户请求和权限。

核对后重新读取 `recover`，用当前令牌在一个检查点事务中保存恢复结果并确认该次失败：

```sh
chorotheia checkpoint --project /absolute/project \
  --summary '已核对的进度及剩余未知工作' --next '继续的具体步骤' \
  --test '实际测试与结果；或未运行原因' \
  --recovery-result '恢复核对结果，含失败/运行中/未知事项' \
  --review-recovery EXACT_CURRENT_RECOVERY_TOKEN
```

结果须非空且不超过 2000 UTF-8 字节，必须提供测试或未运行原因。新失败、检查点、Git 或语义观察证据变化会使令牌失效；单纯追加已排除的工具记录不会使令牌失效。恢复结果和失败确认一起备份、写入或回滚。该动作不确认讨论：讨论仍需经实际核对后分别提供 `--review-discussion TOKEN`，不可绕过缺口或积压。旧的显式 failure_review_token 接口继续可用，但新恢复流程推荐记录结构化恢复结果。Hook、成功的下一次模型请求和普通检查点均不自动完成恢复。

未启用监测、缺少受支持 Hook 或没有可用失败证据时，不能保证自动入口；手动依据检查点和现有证据核对。大于 128 KB 的原生 Hook 载荷可能跳过，需下一次有界事件或手动 `recover`。恢复入口不能保证 Agent 遵循步骤、还原内部思路或恢复原进程的执行位置。

## 从 v1.0.0 / v1.1.0 / v1.2.0 / v1.3.0 / v1.3.1 升级到 v1.3.2

下载并校验新源码包，在解压后的源码目录执行新版本升级器（旧 CLI 不理解未来版本）：

```sh
python3 -B -m chorotheia upgrade --global-install --source "$PWD" --dry-run
python3 -B -m chorotheia upgrade --global-install --source "$PWD"
~/.chorotheia/bin/chorotheia --version
```

升级器只接受已知 1.0.0 / 1.1.0 / 1.2.0 / 1.3.0 / 1.3.1 前驱或相同版本，核验安装记录和全部自有文件哈希。保留旧 core/releases 目录，在同一事务内备份并切换启动器、VERSION 和配置版本元数据，保留其他设置、私有记忆和 Hook 信任记录。修改过的安装文件会使升级拒绝写入；修改过的注册 Skill/Hooks 保留并报告。项目 schema 仍为 1，旧笔记可直接读取；可显式执行 `chorotheia upgrade --project /absolute/project --dry-run` 后更新项目版本，不改写历史检查点。未知旧格式拒绝迁移。

启动器使用隔离 Python 环境并显式加载已安装的版本目录，忽略当前项目及 PYTHONPATH 对模块解析的覆盖；从源码目录升级时使用前述新版本模块命令。观察 Hook 遇到项目写锁竞争时有限重试后给出跳过诊断，不把观察失败变成业务工具失败。
