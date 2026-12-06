# Chorotheia v1.3.2

**Memory beyond context.** · One memory. Any agent.

安全接管原生 Codex 续接转录，保留旧来源和待核对消息；修复原生压缩后的记忆加载。

## 新增与修复

- 新增 `source-continue`：显式指定原生续接文件，先 dry-run 核对证据，再以预览令牌执行。验证会话、history_base、原生目录、文件身份、旧游标及消息摘要；保留旧来源、待核对消息和审核令牌。监测与必要的会话绑定在带备份事务中更新，失败回滚。
- 支持多来源分页，`monitor --session-id ID --source-id SOURCE_ID --page-size 20` 可单独核对保留来源；默认选择活动来源。不自动确认讨论、不语义去重，不淘汰旧来源，总数上限仍为 8。
- 修复 `PostCompact` 返回不受支持的专用输出导致原生 Hook 失败的问题。该回调仅使用通用字段，压缩后的记忆与恢复计划由原生 `SessionStart(source=compact)` 注入。
- 支持从 v1.0.0 至 v1.3.1 升级，保留旧程序、私有记忆、来源观察和原生信任设置。

## 原生验收

在本机 Codex App Server 0.173.0-alpha.4.1 的授权隔离会话中，8 个配置事件均取得原生成功回执；启动及压缩后以随机记忆标记和模型回复验证注入。受控无效模型请求实际失败，失败快照、恢复提示、后续成功轮次及显式恢复确认均通过。正式聊天的原生使用率自然达到 80% 时，额度提醒已实际出现。95% 与账户真正耗尽未实测，不能据此保证所有客户端、版本及中断情形。

## 安装与升级

附件包含源码 ZIP、tar.gz、独立 Skill ZIP 和 SHA256SUMS.txt。校验后解压，新安装先运行 `python3 -B install.py --dry-run`。

已有安装从新源码目录执行：

```sh
python3 -B -m chorotheia upgrade --global-install --source "$PWD" --dry-run
python3 -B -m chorotheia upgrade --global-install --source "$PWD"
~/.chorotheia/bin/chorotheia --version
```

项目元数据按需另行预览升级，不批量改写现有项目。续接接管用法见 [操作文档](docs/OPERATIONS.md)。

## 限制

旧来源存在未观察字节、缺口、积压或非路径来源错误时拒绝接管。原生续接元数据并不证明整个历史等价；缺少历史证据时不猜测迁移。合作锁不能约束外部写入，敏感信息过滤为启发式。Antigravity/Copilot 的真实生命周期未据此验收。保持 local-first、无默认数据库或守护进程；Chorotheia 不调用额外模型 API。未发布至 PyPI/npm，商标查重尚未完成。
