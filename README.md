<div align="center">

<img src="web/public/logo.png" alt="PhotoJetty Logo" width="88" height="88" />

# PhotoJetty

**自托管的 NAS iCloud 照片单向备份工具 · Self-hosted iCloud Photos backup for NAS**

[![License](https://img.shields.io/badge/License-Apache_2.0-2563eb.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776ab.svg)](https://www.python.org/)
[![Docker](https://img.shields.io/badge/Docker-amd64%20%7C%20arm64-2496ed.svg)](deploy/docker/README.md)
[![fnOS Native](https://img.shields.io/badge/fnOS-Native%20FPK-0ea5e9.svg)](deploy/fnos-native/README.md)

</div>

---

PhotoJetty 为家庭与个人 NAS 提供开箱即用的 **iCloud 照片单向备份** Web 管理界面，内置经过扩展的 `icloudpd` 下载引擎，支持多 Apple 账号（国区 / 国际区）、双重认证、可读的定时调度、结构化运行日志、可配置的保留周期与 SMTP 邮件告警。

同一套源码同时支持 **通用 Docker 部署** 与 **飞牛（fnOS）纯原生 FPK 部署**，无需维护两份代码。

## 部署形态对比

| 特性 | 通用 Docker 版（`deploy/docker/`） | 飞牛纯原生 FPK 版（`deploy/fnos-native/`） |
| --- | --- | --- |
| 适用平台 | 群晖 Synology、威联通 QNAP、Unraid、极空间、任意 Linux（`amd64` / `arm64`） | 飞牛 fnOS（`x86`） |
| 运行依赖 | Docker / Docker Compose | 飞牛官方 `python312` 应用（免 Docker、不打包 Python） |
| 安装体积 | 常规容器镜像 | 约 `0.5 MB` 安装包 |
| 目录授权 | 命名卷或宿主机 bind mount + `PHOTOJETTY_EXTRA_ROOTS` | 飞牛「应用权限」直连宿主机路径，无需重建容器 |
| 访问入口 | 局域网 HTTP 或 HTTPS 反向代理 | 飞牛统一网关（私有 Unix Socket + 管理员身份校验） |

## 核心功能

### 多账号与安全认证
- 支持管理多个 Apple ID（支持 `com` 国际区与 `cn` 国区），按账号隔离独立会话目录。
- 原生风格 2FA 验证码输入框，支持 `mfa_no_auto_push` 等认证选项。
- **不保存 Apple 密码与验证码**，凭据仅在认证瞬间于内存传递给引擎。

### 备份任务与调度
- 支持自定义任务名称、目标根目录与相对子目录，防止多任务目录冲突。
- 提供手动立即备份、远程演练（`dry_run`）、文件名预览（`list_names`）与小样本试备份。
- 支持按小时滚动或固定日程定时调度，支持运行中**中止备份、继续备份与取消备份**。
- 可视化拉取账号下的照片库与用户相册列表。

### 目录命名、高级选项与引擎扩展
- 默认采用 `Asia/Shanghai` 时区、按年月目录结构（`{:%Y/%m}`）及 `name-size-dedup-with-suffix` 去重匹配策略；**支持直接接入已有照片的非空目录**（`icloudpd` 自动跳过本地已存在文件）。
- 分类标签页组织全部高级参数：目录与命名、照片库与相册、画质/RAW 与元数据、日期/性能与认证。
- **内置引擎扩展**：支持按任务开关 `--preserve-original-jpeg-extension`（保留 `public.jpeg` 原图原始 `.JPEG`/`.jpeg` 扩展名，默认关闭）。
- **备份与清理分开**：正式备份先下载，再按已保存的高危规则逐项核对。冲突默认保留，不阻塞后续备份。覆盖升级不会替你开启或清除规则。

### 日志、邮件通知与保留策略
- 按任务查看运行记录。任务结果、云端遍历范围、待核验资产和失败资产分别显示；支持搜索全部留存日志、切换分类 / 原文、导出文本 / JSONL 和清理记录。媒体下载的 HTTP 异常日志会列出响应状态、文件名和媒体版本；一次请求失败不表示该资产最终未备份。
- 内置常用 SMTP 预设（Gmail / QQ / 163 / Hotmail / Outlook / iCloud / Foxmail），支持**一站式保存 SMTP 密码与通知设置**、**逗号分隔多收件人告警**，以及投递记录查看与已完结/测试记录清理（保留发送中与未关闭告警）。
- **内置更新检查**：在「系统设置 → 版本与更新」中直接检查 GitHub Releases 最新版本、预览更新内容并提供安装包直链与项目地址（不自动覆盖已安装文件）。
- **可配置保留周期**：在「系统设置 → 存储与清理 → 日志与通知保留周期」中自定义 `1–365` 天（默认 `30` 天），后台每 30 分钟自动巡检清理。运行历史和明细各保留最近 100 次运行，明细最多 10,000 行，达到容量上限时会提前清理旧记录。
- **多根存储检查与试备份清理**：实时检测各授权目录的挂载状态、读写权限与剩余空间，试备份目录每批最多清理 100 个。扫描后发生变化的目录会跳过；清理中断后请重新扫描并核对剩余文件。旧版页面请刷新后重新扫描，清理接口不再接受仅含目录名的请求。

### 安全边界
- 默认以非 `root` 身份运行（通用 Docker 使用 `1000:1000`）。
- 状态卷与归档目录严格配对校验（`.photojetty` / `volume.key`），标记缺失或错配时 fail-closed 拒绝写入。
- 严格拦截符号链接逃逸、父级目录穿越（`..`）、系统敏感目录重叠及未授权来源的写请求（Origin / CSRF 校验）。
- 运行日志及导出显示文件名和路径；Cookie、令牌、密码、验证码等认证信息仍会屏蔽。

---

## 快速开始

### 1. 通用 Docker 部署

```bash
git clone https://github.com/Aanlik/PhotoJetty.git
cd PhotoJetty/deploy/docker
docker compose up -d --build
```

启动后初始化管理员密码（推荐方式）：

```bash
docker compose exec photojetty python -m app.admin
```

默认配置使用命名卷（自动继承 `1000:1000` 属主）并开启 `PHOTOJETTY_ALLOW_HTTP=1`，局域网浏览器访问 `http://<NAS-IP>:8080` 即可使用。

#### 常用环境变量

| 变量 | 说明 | 默认值 |
| --- | --- | --- |
| `TZ` | 容器时区 | `Asia/Shanghai` |
| `PHOTOJETTY_ALLOW_HTTP` | 设为 `1` 允许可信局域网通过明文 HTTP 访问（公网请改用 HTTPS 反代） | `"1"`（Compose 默认） |
| `PHOTOJETTY_TRUSTED_PROXY` | HTTPS 反向代理直连 IP（与 `PHOTOJETTY_EXTERNAL_ORIGIN` 成对设置） | 未设置 |
| `PHOTOJETTY_EXTERNAL_ORIGIN` | 反向代理外部固定 HTTPS Origin（不含尾斜杠） | 未设置 |
| `PHOTOJETTY_ADMIN_PASSWORD` | 首次启动可选：自动创建管理员密码（至少 8 位，创建后请立即移除） | 未设置 |
| `PHOTOJETTY_EXTRA_ROOTS` | 额外挂载到 `/mnt/nas/<名称>` 的照片根目录，冒号分隔（禁止符号链接与 `..`） | 未设置 |

> **提示**
> - 如需将 `/state`、`/archive` 改为宿主机目录 bind mount，请先执行 `mkdir -p state archive && chown 1000:1000 state archive`。
> - 如需启用 SMTP 密码加密密钥，在 Linux 宿主机的 `deploy/docker` 下执行 `sudo sh ./create-smtp-key.sh`，并在 `volumes` 中只读挂载到 `/run/secrets/photojetty-smtp:ro`。
> - 更多细节见 [deploy/docker/README.md](deploy/docker/README.md)。

### 2. 飞牛纯原生 FPK 安装与构建

可直接从 [GitHub Releases](https://github.com/Aanlik/PhotoJetty/releases) 下载已构建好的 `photojetty-native-x.y.z.fpk` 在飞牛应用中心手动安装（依赖官方 `python312` 运行时，安装时会自动创建独立虚拟环境并拉取依赖）。新装版本不再自动创建默认共享文件夹，首次打开会引导前往飞牛「应用权限」授权任意照片目录。

如需自行从源码构建，请准备 Node.js、Python 3.12 环境及飞牛打包工具 `.build/fnpack`：

```bash
python -B deploy/fnos-native/build.py
```

默认产出不带商店签名的侧载包 `.build/photojetty-native-<版本>.fpk`（约 `0.5 MB`）。更多说明见 [deploy/fnos-native/README.md](deploy/fnos-native/README.md)。

---

## 项目结构

```text
app/                  FastAPI 后端、任务目录、调度器、存储校验与运行时逻辑
web/                  React + TypeScript + Vite 前端界面
engine/               内置 icloudpd fork 源码（保留上游 MIT 许可）
deploy/docker/        通用 Docker 多阶段镜像、Compose 与部署说明
deploy/fnos-native/   飞牛纯原生 FPK 构建脚本、启动入口与说明
deploy/gateway_key.py 飞牛部署密钥初始化与授权目录同步工具
```

## 本地开发与构建

```bash
# 前端类型检查与构建
cd web
npm ci
npm run build
npm run build:gateway

# 构建飞牛纯原生 FPK
cd ..
python -B deploy/fnos-native/build.py
```

## 安全说明

- 请勿将开启 `PHOTOJETTY_ALLOW_HTTP=1` 的实例直接暴露到公网；公网访问请配置 HTTPS 反向代理。
- 1.7.3：飞牛原生安装包内置更新说明；备份与清理行为和 1.7.2 相同。
- 1.7.2：修复本地同步删除的连续两轮确认，禁止与孤立文件隔离同时启用。试备份清理会跳过扫描后发生变化的目录，中断后可重新扫描，每批最多 100 个。明确运行历史与日志明细的容量上限。
- 1.7.1：运行日志支持按任务筛选和分页，修复跨保留周期的记录提前消失、跨窗口删除后仍显示旧明细等问题。修正概览的日志跳转、最近备份、任务状态和隐藏提示定位，明确邮件通知清理时机。
- 1.7.0：重构概览、Apple 账号、冲突处理、运行日志和系统设置。冲突支持跨页批量处理，每页最多显示 200 条；日志支持按文件名或错误码搜索和导出，检查更新时弹窗显示结果。
- 1.6.0：修复飞牛统一网关默认 HTTP 入口下的目录检查、添加账号和保存任务；安装和升级失败会在应用中心显示具体原因。应用中心版从飞牛应用中心更新，侧载版保留 GitHub Release 检查。
- 1.5.10：统一应用内操作确认弹窗，更新飞牛安装包内的完整应用介绍。
- 1.5.9：在 Apple 账号页可删除任务；删除账号的最后一个任务时同时清除本地登录会话，不删除 NAS 或 iCloud 照片。
- 1.5.8：飞牛应用停止不再依赖当前 Python 环境选择记录，并新增按引用检查的离线环境清理工具。
- 1.5.7：飞牛原生包不再替换旧版 Python 环境；升级中断后可以重试，不再被旧版留下的环境备份阻塞。
- 1.5.6：清理配置变更会撤销待执行批准；运行日志分开报告隔离与清理待核对，fnOS 纯代码升级复用检查通过的 Python 环境。
- 1.5.3：在「已有文件待核验」内可隐藏单条或本任务当前全部提示。隐藏只影响列表，不认领、不覆盖、不删除文件；后续发现的变化或清理冲突另行提示。
- 1.5.2：从 icloudpd 切换或覆盖升级后，正式备份扫描到同名同大小、但尚无归属证据的已有文件时，在「冲突处理」按任务折叠汇总，不计下载失败。不需要重新下载；汇总不代表文件已核验，也不授权删除。大小异常、归属冲突及无法安全执行的清理仍单列。
- 1.5.1：在侧边栏「冲突处理」按任务查看原因，批量保留、另存、复核或撤回。批量选择限当前任务和本页，不会选中隐藏记录。清空已结束日志不会删除照片、资产索引、未处理冲突或尚待执行的决定。
- 高危规则只对正式备份生效。同步删除本地文件和孤立文件隔离只能选择一种。首次升级到此保护机制或重新启用规则后，需重新建立本地清理基线。删除云端和孤立文件隔离需要已验证的本地副本及 XMP。本地同步删除不强制导出 XMP，但仍要求本地文件已验证、连续两轮完整扫描均确认不在活跃图库且在「最近删除」中匹配；已登记的侧车也会一并核验。按清单删除首次匹配需要确认到具体云端记录。试备份不清理。如果已在旧版手动保存为「仅下载」，请只重新开启确实需要的规则。
- 在「冲突处理」中，已有归属证据的本地同步删除冲突可逐条「放行删除」。核对 NAS 路径后确认，下次符合清理条件的正式备份只复核并删除这一份本地原件；不会放行同组文件、其他冲突或 iCloud 删除。执行前可撤回，任务设置变化或执行时发现文件状态、云端归属或其他资产引用不符合条件，也会撤销放行。
- 只剩清理问题时，运行显示「备份完成 · 清理待核对」。在「运行日志 → 清理」可查看本地文件实际删除或保留的明细；iCloud 清单不完整和资产备份失败仍单独报错。
- 本地同步删除会先将同一资产的原件、实况视频及已登记的 XMP 移入同一个隔离批次，全部验证后才开始永久删除。若中断，在「冲突处理 → 清理恢复」查看清单路径；更换备份目录或删除任务后，记录仍会保留。用有权读取隔离目录的 NAS 管理员打开对应图库根目录下的 `.icloudpd-pruned/<批次>/recovery.json`，对照 `original` 和 `quarantined` 位置恢复仍在隔离中的文件；原位置已有文件时不要覆盖。处理完后点「确认已处理」关闭提示；此操作不会移动或删除文件，批次也不会自动继续删除。

- 升级或迁移时请妥善保留状态卷与加密密钥文件（如 `smtp.key` / `volume.key`），切勿随意删除或重建。

## 开源协议与声明

- PhotoJetty 主项目基于 **[Apache License 2.0](LICENSE)** 开源。
- `engine/` 目录内置的 `icloudpd` fork 保留其上游 **[MIT License](engine/LICENSE.md)**（详情见 [engine/UPSTREAM.md](engine/UPSTREAM.md)）。
- PhotoJetty 与 Apple Inc. 无任何官方隶属关系。

## 支持与赞赏

如果 PhotoJetty 对你有帮助，欢迎请作者喝杯咖啡：

<div align="center">
  <img src="assets/sponsor.jpg" alt="赞赏码" width="240" />
</div>

**在「冲突处理」批量处理**：先选备份任务，再勾选单项、本页多项或当前筛选的全部记录。默认每页 10 条，可切换为 20、50、100 或 200 条；滚动列表时，已选数量和批量操作留在视口底部。翻页或切换每页条数会保留选项，切换筛选或任务会清空选项。确认前可查看可操作及会跳过的数量；全选后的新记录不会自动加入这次操作。已隐藏提示可在「已有文件待核验」旁恢复，隐藏与恢复都不会核验、移动或删除文件。

**复核所选清理**只按当前记录汇总状态，不排队、不授权、不删除。要安排清理，打开对应的文件详情；清理待办中的本地永久删除须逐文件「放行删除」。

**核验并接纳已有文件**：在「已有文件待核验」中选择需要核验的记录，或将本任务所有符合核验条件的文件排队。下次正式备份会将对应云端原件与 NAS 文件逐字节比对。通过才登记，不覆盖、另存或改属主；实况照片按组件核验。已登记的文件适用任务原有清理规则。已结束的观察单独显示，不计入活跃异常；待核验与失败资产在运行日志中分列。可手动清空已结束的冲突日志，或由「系统设置 → 日志保留天数」定期清理；待处理项、排队操作和备份核验台账不受影响。

**仅写 XMP** 只为正式备份已验证、且本地未被替换的媒体写侧车。文件名和大小相同也不能证明是同一张照片；没有对应记录时会保留原文件并报告未完成。首次使用请先运行正式备份。[目录绑定告警与恢复](deploy/fnos-native/README.md#目录绑定告警怎么处理)
