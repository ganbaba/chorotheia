# Chorotheia v1.3.0

**Memory beyond context.** · One memory. Any agent.

改进大项目状态查询、讨论核对与会话连续性；继续使用 Python 3.9+ 标准库、Markdown、JSON 和只读 Git，无默认数据库、守护进程或额外模型 API。

## 新增与改进

- `status` 跳过原始项目全树扫描，明确标记完整审计未执行；`audit` 流式读取旧版排序清单，清单损坏或超限时报告未完成。清单上限 512 MiB、单值上限 1 MiB；完整审计仍需全树哈希并在内存保存当前快照。
- `monitor --session-id ID --page-size N` 可分段重放和核对可见讨论。检查点使用当前段令牌确认前缀，保留未读消息；来源、摘要、令牌或范围校验失败时拒绝确认。
- `status` 和 `doctor` 显示本地 Hook 命令运行及快照诊断，保存在私有状态，不记录事件载荷。命令记录不能证明原生平台触发、已信任或模型已读取注入内容。
- `session bind` 支持把 Codex 父目录聊天显式关联到已初始化子项目，保留原生工作目录和权限；观察须显式启用，并从绑定边界开始。
- `source-rebind` 为设备号变化提供预览、证据复核和带备份事务的显式迁移；要求来源身份、游标锚点及待核对消息摘要吻合，保留原游标及讨论。证据不能证明整份转录未改变。
- 支持从 v1.0.0、v1.1.0 和 v1.2.0 升级，保留旧程序、项目记忆、监测状态与原生信任配置。已编辑的安装文件不会被静默覆盖。

## 下载与升级

附件包含源码 ZIP、源码 tar.gz、独立 Skill ZIP 和 SHA256SUMS.txt。校验 SHA-256 后解压；独立 Skill 仍需 CLI。

新安装先运行 `python3 -B install.py --dry-run`，核对后运行 `python3 -B install.py`。已有安装从新源码目录执行：

```sh
python3 -B -m chorotheia upgrade --global-install --source "$PWD" --dry-run
python3 -B -m chorotheia upgrade --global-install --source "$PWD"
~/.chorotheia/bin/chorotheia --version
```

已有项目可先预览 `chorotheia upgrade --project /absolute/project --dry-run`，再按需更新项目版本。完整使用方式与限制见 [操作说明](docs/OPERATIONS.md)。

## 限制

讨论观察默认关闭，原生事件及信任仍需在各自环境实际验证；无法恢复隐藏思路或原进程位置。大于 8 MiB 的转录记录会保留明确缺口。设备迁移要求至少一条可重放的待核对消息，遇到来源缺口、积压、改写或证据不符时拒绝迁移。敏感信息过滤为启发式，合作锁不覆盖外部进程全部竞态；未知旧格式拒绝猜测迁移。未发布到 PyPI/npm，商标查重尚未完成。
