# PhotoJetty 飞牛纯原生版（免 Docker）

使用 `fnpack create --template native` 构建，**不包含 Docker 镜像、不打包 Python 本体**。

## 特点
- **依赖官方运行时**：`manifest` 声明 `install_dep_apps = python312`，由飞牛应用中心引导安装 `Python 3.12`，不回退到系统 Python。
- **极致轻量化**：`.fpk` 安装包仅包含 PhotoJetty 后端、前端构建产物及内置 `icloudpd` 引擎源码（约 `0.5 MB`），首次安装/升级时在 `${TRIM_PKGVAR}/python-envs/` 内自动安装 Python 依赖（支持清华镜像源兜底）。
- **零多余默认目录**：不再自动创建 `PhotoJetty-V1` 默认共享文件夹；新装后网页会给出清晰的「应用权限」目录授权引导。
- **按分发渠道更新**：应用中心版请通过飞牛应用中心更新；侧载版可在「系统设置 → 版本与更新」查看 GitHub Release，且仅在 Release 已列出 `.fpk` 附件时展示直链。
- **零容器重建**：在飞牛「应用权限」中授权任何 NAS 文件夹后，`cmd/config_callback` 会直接更新 `authorized-mounts.json`（`native: true`），原生进程立即可访问宿主机真实路径，彻底告别容器重建。

## 从飞牛桌面打开

应用注册在统一网关的 `/app/photojetty`，使用飞牛系统的访问地址，支持默认 HTTP 和 HTTPS，无需开放独立端口。网关验证系统会话后，经私有 Unix Socket 转发请求；PhotoJetty 只允许飞牛管理员访问。

HTTP 写请求即使不带 `Sec-Fetch-Site`，也必须带有效的 `Origin`、应用专用请求头和 JSON 请求体。应用核对网关转发的 `Host`；若包含端口，也核对端口（默认 HTTP 的 `:80` 等同于省略端口）。HTTPS 的同源检查保持不变。

## 本地构建命令

```bash
# 需预先安装 Pillow（pip install pillow）及放置 fnpack 可执行文件（或通过 --fnpack / FNPACK_BIN 指定）
.venv/bin/python -B deploy/fnos-native/build.py
```

默认使用 `app/deployment.py` 中的源码版本，产出 `.build/photojetty-native-<版本>.fpk`。正式发布时用 `--version` 明确指定与发布标签一致的版本号。

发布前在 `docs/fnos/changelog/<版本>.txt` 编写简短的中文更新说明。构建时会把对应版本的内容合并成一行写入 FPK 根目录 `manifest` 的 `changelog` 字段；没有对应说明的构建不写入该字段。

> 注意：纯原生版与旧 Docker 过渡版 `photojettyshare` 使用独立 `appname = photojetty`，不会覆盖已有运行实例。


默认构建供手动侧载，不带商店签名。提交应用中心时，在已配置开发者证书的机器上运行：

```bash
.venv/bin/python -B deploy/fnos-native/build.py --version 1.7.3 --channel store --signed
```

测试并提交对应版本的 `.build/photojetty-native-<版本>-signed.fpk`。签名失败时构建终止，不会改用调试包。

GitHub 标签发布使用 `--channel sideload --signed`，签名不改变侧载渠道。发布需要仓库 Actions Secrets `FNOS_DEVELOPER_KEY`、`FNOS_DEVELOPER_CERT`（PEM 内容）；缺少配置时不发布 FPK。非标签手动构建只产生调试制品。若只想离线验证应用中心版的更新界面，可用 `--channel store` 生成未签名的 `-store-test.fpk`。

## 升级复用 Python 环境

Python 运行时标识和两份依赖清单一致、且现有环境能导入运行依赖并通过 `pip check` 时，升级不联网重装；仍会同步目录授权。安装输出以秒为单位标记阶段。

新包在自己的应用目录记录所用的 Python 环境。依赖变更时在独立目录构建，安装或授权同步失败不会覆盖旧环境；飞牛若恢复旧应用包，旧包仍会使用原环境。相同依赖和运行时会复用已有环境，首次从老版本升级会另建一次。旧版使用的 `venv` 和可能遗留的 `.previous-venv` 均不移动、不删除，也不再用来阻止升级。旧环境保留用于回退，不会在启动时自动清理。如果此前的 v1.5.6 更新已把旧包的环境换掉，先恢复与旧包匹配的环境再把它作为回退点。本修复不会猜测或替换旧包的环境。应用数据与归档的回退仍按下节操作。

## 清理不再使用的 Python 环境

仅在需要回收空间时操作。先在应用中心停止 PhotoJetty，等备份任务退出；清理期间不要启动、更新或回退应用。工具不自动删除环境，也不会碰旧版的 `venv`、`.previous-venv`、应用数据或照片。

将仓库中的 `prune_envs.py` 和 `runtime_path.sh` 一起复制到管理员自己的目录（不要以 root 执行应用目录内可被服务账号修改的脚本），然后在 NAS 上先列出可清理的环境：

```bash
sudo /usr/bin/python3 ./prune_envs.py \
  --state /var/apps/photojetty/var \
  --app /var/apps/photojetty/target \
  --rollback-app /path/to/saved-app-directory
```

`--rollback-app` 指向仍需保留的、含 `.pj-python-env` 的已解包回退目录；可以重复指定。只有确认没有这类回退目录时，才改用 `--no-rollback-apps`。无法确认有哪些回退目录时，先不清理。核对列表后，在原命令末尾加 `--account photojetty --remove env.XXXXXXXX`（`photojetty` 是正式包的运行账号，其他包请填写其实际账号），每次删除一个指定环境；当前包、所列回退包引用的环境，以及服务账号仍有进程时的任何环境，都会被拒绝删除。指定账号与当前环境、记录或待删环境的文件归属不一致时也会拒绝删除。

## 升级前留好回退点

先停应用，让所有下载退出。保存当前版本的 FPK，离线备份**整个状态目录**（包括任务 TOML、SQLite 数据库及其伴随文件、账号会话、目录绑定和密钥）；外部挂载的 SMTP 密钥、归档卷上的原归属标记和旧清单也要分别保留。为归档卷创建只读快照。备份含机密，应只允许管理员读取。

1.5.0 首次启动会在状态目录生成 `before-asset-index-v1`，它只保存迁移涉及的配置和数据库，不是整机备份。要回退，先停新版，另外保留新版状态，再用**对应的旧包和旧状态备份**恢复到原路径，保持原卷、授权和密钥，先检查目录后再开调度。不要为回退而删除新版已经下载的照片。

### 目录绑定告警怎么处理

升级前请备份完整状态目录，特别是 `root-bindings.json` 及隐藏的绑定标记。若提示“目录绑定账本缺失或损坏”，先停服务，从**同一部署**的状态备份恢复原账本，再启动并检查目录；不要删除初始化标记、手写空列表或格式化照片盘。如果账本完好、只是磁盘归属标记不匹配，请先核对挂载的确是预期照片盘，再决定是否手动重新绑定。升级时发现旧任务已指定外部目录但没有账本，也会先要求验证原盘。
