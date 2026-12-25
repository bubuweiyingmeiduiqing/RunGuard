# RunGuard

[English](README.md) · Linux · Python 3.10 及以上 · Git 2.28 及以上 · Apache-2.0

RunGuard 在定时任务启动前，把本地代码和参数与已批准的 Git 提交逐个比对。一次安装可以管理多个项目，运行目录无需包含 `.git`。0.1.0 适用于直接部署源码或脚本的小型应用。

| 检查情况 | 处理结果 |
| --- | --- |
| 本地文件与批准版本一致 | `OK`，正常启动 |
| 上游更新了本项目，已部署文件仍完整 | `PENDING`，提示待更新并放行 |
| 本地文件修改、缺失、多出受检文件，或尚未批准 | `BLOCKED`，拒绝启动 |
| 无法获取远端 | 有效期内可使用上次成功获取的快照，标记 `cached`。没有可用快照时阻断 |

## 三分钟验证

在源码根目录执行。演示脚本使用临时 Git 仓库，先运行一次正常任务，再修改参数文件，验证第二次启动被拦截。演示和测试无需访问外部仓库。

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
bash examples/demo.sh
python -m unittest discover -s tests -v
```

## 接入现有项目

1. 将[示例配置](examples/projects.example.yaml)复制到应用目录外的私有目录。替换仓库地址、分支、路径和允许执行的命令，删除不用的示例项目。私有仓库可使用只读部署密钥或 Git 凭据管理器。
2. 按原流程部署，从已审核的发布记录取得完整的 40 位提交号。批准时，工具会实时获取指定分支，确认该提交属于分支历史，并对照 Git 中的文件内容检查本地目录。
3. 将定时任务入口切换到 RunGuard。部署过程和运行过程应互斥。

```bash
install -d -m 700 ~/.config/runguard
cp -n examples/projects.example.yaml ~/.config/runguard/projects.yaml
# 编辑配置，设置 RELEASE_SHA 为批准的提交号后再继续
runguard list
runguard approve worker "${RELEASE_SHA:?请设置批准的提交号}"
runguard status worker
runguard run worker
runguard check --all
```

每次正式发布、回退或调整项目检查规则后，都要重新批准。可附加 `--deployed-at 2025-01-15T09:00:00+08:00` 记录外部提供的部署时间。工具会单独记录批准时间。不要将本地目录的现状自动认定为可信版本。

## 配置说明

| 配置项 | 用法 |
| --- | --- |
| `repositories` | 支持 GitHub HTTPS 或 SSH 地址，默认分支为 main。也接受可信本地镜像的绝对路径，后者无法独立证明来源于 GitHub |
| `source` / `runtime` | 仓库内源码子目录与本地运行目录。原地运行时，前者填点号，后者填检出目录 |
| `code` / `config` | 代码和参数文件匹配规则。默认代码为 `*.py`。按相对路径匹配，区分大小写，星号可跨目录。每条规则至少命中一个基准文件，参数分类优先 |
| `map_config` | 键为本地相对路径，值为仓库根目录下对应的文件路径 |
| `exclude` | 排除日志和临时目录。排除目录不得作为代码加载路径 |
| `version` | 从受检 YAML 或 JSON 的指定字段读取非敏感版本号，如 `meta.version`。未配置时显示 Git 提交号前缀 |
| `commands` | 允许执行的完整参数数组。可执行程序必须使用绝对路径。默认运行第一条，显式传入时必须与其中一条完全相同 |
| `deny_env` | 禁止通过指定环境变量覆盖配置，变量存在即阻断。其他环境变量由子程序继承 |
| `cache_seconds` | 默认允许使用 86400 秒内的快照，设置为 0 要求在线检查。批准版本必须在线取得新快照 |

## 常用命令与记录

- `runguard init` 创建空配置。`runguard add NAME --url URL --runtime DIR` 生成 Python 项目模板，默认没有可执行命令。此命令会以兼容 YAML 的 JSON 格式重写配置并丢失注释，复杂项目直接编辑示例即可。
- `status`、`check` 和 `diff` 执行相同的即时检查，省略项目名时检查全部。`history [NAME]` 查看本地审计记录。
- `runguard run worker -- /usr/bin/python3 job.py` 只接受配置中允许的命令，不进行 Shell 展开。检查被阻断返回 2，启动后沿用原程序退出码。
- `runguard -c PATH --json --offline check --all` 使用指定配置离线检查，每个项目输出一行 JSON。全局参数放在子命令之前。
- 上游时间为相关文件路径最近的 Git 提交者时间，本地时间为受检文件的最大修改时间。工具生成的时间使用东八区。文件修改时间仅用于排查。查看 `changes` 可了解变动文件和类型，不输出参数值。
- 每个配置目录只放一份策略。旁边的 `.runguard/` 存放独立 Git 裸仓库、批准记录和 `audit.jsonl`。为仓库历史预留空间，定期轮换日志。

## 安全边界

保护启动器、Git 配置、规则、缓存、批准记录和调度入口。同一账号同时运行检查器和业务程序时，适合防范误改。拥有这些文件写权限或能直接运行原程序的人可以绕过检查。工具没有主机级强制拦截、签名验证和持续监控功能。

检查范围限于规则选中的普通文件，按 SHA-256 比对内容。未排除的软链接会被拒绝。依赖、解释器、动态输入需另行管理。建议使用不可变发布目录，缩短检查后文件仍可被修改的窗口。暂不覆盖 Git LFS、子模块、构建转换或大型模型文件。分支历史只能说明提交可追溯，是否经过审批需要独立控制。

报告包含文件名、项目名、版本号和提交号。不要公开真实配置、缓存和日志。工具仅通过 Git 获取远端内容。
