# Clash Party → Fedora COPR（自动同步正式版）

本仓库是独立的、非官方的 RPM 打包工程，不是 Clash Party 源码的 Fork。

**默认目标**：桌面版 Fedora 44 / x86_64，后续可在 COPR 增加其他 Fedora 版本的 x86_64 chroot。上游发布正式版后每两小时检查一次，比较 COPR 构建历史，确认有更新才重新打包、提交。

## 目录

- `clash-party.spec.in`：完整的 Spec 模板。由脚本填入真实版本、哈希、上游 RPM 的依赖、脚本及文件清单；不要直接上传此模板。
- `update.py`：查询、下载、生成 Spec、本地构建及验证、提交 COPR。
- `.github/workflows/update.yml`：定时及手动工作流。
- `tests/test_update.py`：更新判定、输入验证和 Spec 生成的单元测试。

工作流会先生成可直接使用的 `clash-party.spec`，在 Fedora 容器中执行 `rpmbuild -ba`，验证后上传 **SRPM**。COPR 不需要访问 GitHub，也不必设置 SCM、GitHub Webhook 或 Enable Internet Access。

## 1. 创建 COPR 项目

1. 登录 [COPR](https://copr.fedorainfracloud.org/)。
2. 点击 **New Project**。
3. Project Name 填 `clash-party`（也可以使用自己的名字，例如 `clash-party-auto`）。
4. Description 填 `Unofficial repackaging of official Clash Party releases for Fedora. Not affiliated with upstream.`。
5. Chroots 先勾选 `fedora-44-x86_64`。可按需要增加 COPR 页面实际提供的其他 x86_64 chroot，例如 43、45、Rawhide；不要勾选 aarch64。
6. 构建网络访问留为关闭；其他选项保持默认。
7. 不需要添加 Package；第一次上传 SRPM 时 COPR 会创建 clash-party 软件包。
8. 创建后记住项目的完整名称，例如 `your-fas-username/clash-party`。这里的用户名是 Fedora Account 用户名，不是 GitHub 用户名。

可选的命令行方式（先将 API 配置保存到本机 `~/.config/copr`）：

```bash
sudo dnf install copr-cli
copr-cli create clash-party --chroot fedora-44-x86_64
```

## 2. 创建 GitHub 仓库

在 GitHub 创建一个普通仓库，例如 `clash-party-copr`。将本目录的文件全部提交到默认分支，尤其不要漏掉隐藏目录 `.github/workflows`。

如果先创建了一个空仓库，可以在本目录运行：

```bash
git init -b main
git add .
git commit -m "Initial Clash Party COPR packaging"
git remote add origin https://github.com/YOUR_GITHUB_USERNAME/clash-party-copr.git
git push -u origin main
```

不需要把官方项目 Fork 到自己账号。GitHub Actions 的 GitHub API 访问使用自动提供的 `GITHUB_TOKEN`，不需要创建额外 GitHub PAT。

## 3. 配置仓库 Variables 和 Secret

打开 GitHub 仓库 **Settings → Secrets and variables → Actions**。

在 **Variables** 创建：

| Name | Value |
|---|---|
| COPR_PROJECT | your-fas-username/clash-party |
| COPR_PUBLISH_ENABLED | false（先验证，之后改为 true） |
| PACKAGING_RELEASE | 1（可不创建，默认 1） |

在 [COPR API 配置页面](https://copr.fedorainfracloud.org/api/) 获取 API 配置。把页面中提供的整个 INI 配置复制到 GitHub Actions 的 **Secrets → New repository secret**：

- Name: `COPR_CONFIG`
- Secret: 完整 INI 内容，例如以下格式（示例不是可用凭据）：

```ini
[copr-cli]
login = YOUR_API_LOGIN
username = YOUR_FAS_USERNAME
token = YOUR_API_TOKEN
copr_url = https://copr.fedorainfracloud.org
```

不要把真实凭据提交至 Git 仓库、写进 Spec、工作流或日志。API Token 如过期或轮换，在 COPR 获取新配置并更新 Secret。

## 4. 首次验证（不发布）

1. 打开 GitHub 仓库 **Actions → Sync Clash Party to COPR → Run workflow**。
2. 保持 **publish** 不勾选，点击 Run workflow。
3. 检查 Actions 日志。成功时生成的 Artifact `clash-party-packaging-report` 包含：
   - `clash-party.spec`：真正可由 rpmbuild 使用的完整 Spec（相应二进制 RPM 与源码 tarball 作为 Source0/Source1）。
   - `metadata.txt`：上游 RPM 文件清单、权限、依赖、原脚本、重包后对比信息。
   - `release.json`：版本、上游下载 URL、SHA-256 等。
4. 检查上游 RPM 的许可证与对应源码、依赖、安装/卸载脚本，以及 TUN 辅助服务行为。确认允许并满足重新分发义务后再公开发布。GPL 源码义务与 bundled Electron、Mihomo、其他依赖等许可证需要逐一确认。Source1 只是应用在对应 tag 的源码快照，不等价于对所有 bundled components 的完整对应源码证明。

默认不会把 RPM 安装到 Actions 容器、不会运行其安装/卸载脚本，不会启动 TUN 或代理。因此本地构建成功不是实际运行测试；首次 COPR 结果应在 Fedora 虚拟机或测试机验证。

## 5. 正式发布及自动更新

1. 将变量 `COPR_PUBLISH_ENABLED` 改为 `true`。
2. 手动运行一次工作流，勾选 **publish**。
3. 进入 COPR 的 **Builds** 查看新增构建。工作流等待构建到成功、失败或超时。超时不意味着已撤销 COPR 构建。
4. 在 Fedora 测试机验证 DNF 安装、升级与卸载，并测试 KDE/Wayland、桌面图标、订阅切换、系统代理和 TUN 模式。
5. 之后工作流以 UTC 的 00:17、02:17、04:17 等时间检查新版本（北京时间同样是偶数小时的 17 分）。

调度可能延迟；GitHub 公共仓库 60 天没有活动可能禁用定时任务。建议定期检查 Actions；重新启用或使用私有仓库（受 GitHub Actions 配额约束）。

## 6. 切换 Fedora 的软件仓库

把下面的 `your-fas-username` 换成你自己的 Fedora 用户名。如果项目名不是 clash-party，也相应修改。

```bash
sudo dnf copr disable moseyah/clash-party
sudo dnf copr enable your-fas-username/clash-party
sudo dnf upgrade --refresh clash-party
```

若尚未安装软件，执行：

```bash
sudo dnf install clash-party
```

两个 COPR 项目均使用 RPM 名称 clash-party，通常可直接升级而不需要卸载；版本完全相同则可能需要 `sudo dnf reinstall clash-party`（先确认旧仓库已禁用，并查看 DNF 的交易计划）。升级前请备份应用配置和订阅，不在生产机器首次试验。

## 工作流如何保证不会重复提交

- 查询 GitHub 上游 `releases/latest`，只接受正式的 `vX.Y.Z` 和准确的 x86_64 RPM 资产名。
- 必须有 GitHub 返回的 SHA-256 digest，下载后核对长度、哈希、RPM 内部摘要、架构与版本。如果 digest 缺失或资产命名改变，停止而非盲目下载替代品。
- 直接从 COPR 构建历史比较上游版本和本仓库的数字 Release；已有成功构建或者更高版本则跳过。
- 有任何进行中的构建即跳过；同一版本失败最多自动重试至累计 3 次。修复问题后手动运行且勾选 **retry_failed** 允许再尝试。
- 如果需要修复打包规则但上游版本不变，将 `PACKAGING_RELEASE` 加 1（例如 2）；保留后续版本继续使用该值也可以。无需强制重复发布同一个 NVR。若增加 chroot，需要为已发布版本补构建，可递增 Release 后重新运行。
- 对 API 响应不符合预期的情况直接失败，不会把读取失败误判为“没有更新”。不会对不确认结果的 POST 盲目重试。
- Actions concurrency 防止仓库内的自动及手动运行相互重叠。

## 打包策略与已知边界

原 COPR 项目仅解包复制。本工程保留相同方法，但根据官方 RPM 的头部生成：
- 依赖、依赖版本关系、常见脚本阶段依赖、Provides/Conflicts/Obsoletes 与弱依赖；
- 常见 shell 安装、卸载、事务脚本（不自行发明 TUN 提权操作）；
- 文件及目录路径、模式、root 所有权、常见 RPM 文件标记与文件 capabilities；
- 上游版本和内容摘要；在可比较时验证 payload 文件 digest。

`AutoReqProv: no` 和禁用自动二进制处理是刻意的：这里是重打包，而不是重新编译。不会为了构建成功擅自删掉上游依赖。如果上游依赖不能在 Fedora 解析，需要人工适配。上游脚本发生变化时会按上游原样纳入重包，**不是安全审计**。COPR 软件包会以 root 权限执行安装脚本；启用无人值守发布意味着你信任上游正式版发布链路。建议检查新版本日志，或在自己的仓库部署环境中添加审批门槛。

对触发器、非标准脚本解释器、非常规文件路径/用户/文件类型等没有实现通用 RPM 克隆，会失败并要求人工检查。不是逐字节复制所有 RPM header（例如签名、构建时间、验证掩码、重定位等）。重新签名由 COPR 完成，不保留上游 RPM 签名，GitHub 发布资产 digest 是完整性校验，不是独立签名验证。

在原作者当前 Spec 和 Clash Party 2.0.6 Release 信息基础上制作。生成器、单元测试和 YAML 结构可本地检查；**尚未在真实 Fedora 44 和当前上游 RPM 上跑通，必须完成首次 dry-run 和 COPR 实际测试。**

## 参考

- 原 COPR Spec: https://download.copr.fedorainfracloud.org/results/moseyah/clash-party/fedora-44-x86_64/11366034-clash-party/clash-party.spec
- Clash Party: https://github.com/mihomo-party-org/clash-party/releases/latest
- COPR: https://docs.copr.fedorainfracloud.org/user_documentation.html
- COPR Python client: https://python-copr.readthedocs.io/en/latest/client_v3/proxies.html
- RPM Spec: https://rpm.org/docs/latest/manual/spec.html
- GitHub schedule events: https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule
