# Chorotheia v1.3.1

**Memory beyond context.** · One memory. Any agent.

改进来源迁移、活动会话核对和来源诊断，包含此前未发布的压缩缺口核对。继续使用 Python 标准库和本地文件，无默认数据库、守护进程或模型 API。

## 改进

- 零待核对消息也可预览来源设备号迁移；须有注册时或原绑定保存的文件头哈希，并验证 inode、游标锚点及所有权。旧来源缺少历史证据时继续拒绝；不补造证据、不重置游标。
- 分段回放期间允许追加：重新校验已读取范围，未扫描的新消息仍待后续观察。改写、替换、截断或复核期间继续变化时拒绝或要求重试。
- `monitor --details` 提供来源健康状态、最后成功扫描时间、固定错误类别及处理建议；可只读检查旧错误，不清除错误或确认讨论，不保存异常原文。
- `gap-reconcile` 支持对满足原绑定和摘要证据的完整超大压缩记录执行显式缺口核对；预览令牌及事务备份保护写入，核对后仍需逐段审核讨论。
- 支持从 v1.0.0 至 v1.3.0 升级，保留旧程序、私有记忆和原生信任设置。

## 安装与升级

附件包含源码 ZIP、tar.gz、独立 Skill ZIP 和 SHA256SUMS.txt。校验 SHA-256 后解压，新安装使用 `python3 -B install.py --dry-run` 预览。

已有安装从解压后的新源码目录执行：

```sh
python3 -B -m chorotheia upgrade --global-install --source "$PWD" --dry-run
python3 -B -m chorotheia upgrade --global-install --source "$PWD"
~/.chorotheia/bin/chorotheia --version
```

项目升级需另行预览 `chorotheia upgrade --project /absolute/project --dry-run`；无需批量改写已有项目。完整用法见 [操作文档](docs/OPERATIONS.md)。

## 限制

历史证据不能证明整个转录从未变化，合作锁不能约束外部进程。旧来源无历史文件头证据时，零消息迁移仍拒绝。缺口核对仅支持符合证据要求的原绑定会话和完整 `compacted` 记录，不能恢复隐藏推理。原生 Hooks 和额度数据仍受平台实际能力与信任设置限制；敏感信息过滤为启发式。未发布到 PyPI/npm，商标查重尚未完成。
