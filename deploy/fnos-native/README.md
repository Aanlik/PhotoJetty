# PhotoJetty 飞牛纯原生版（免 Docker）

使用 `fnpack create --template native` 构建，**不包含 Docker 镜像、不打包 Python 本体**。

## 特点
- **依赖官方运行时**：`manifest` 声明 `install_dep_apps = python312`，由飞牛应用中心引导安装 `Python 3.12`，不回退到系统 Python。
- **极致轻量化**：`.fpk` 安装包仅包含 PhotoJetty 后端、前端构建产物及内置 `icloudpd` 引擎源码（约 `0.5 MB`），首次安装/升级时在 `${TRIM_PKGVAR}/venv` 内自动安装 Python 依赖（支持清华镜像源兜底）。
- **零多余默认目录**：不再自动创建 `PhotoJetty-V1` 默认共享文件夹；新装后网页会给出清晰的「应用权限」目录授权引导。
- **内置更新检查**：在「系统设置 → 版本与更新」中直接检查 GitHub Releases 最新版本、预览更新说明并提供 `.fpk` 直接下载链接与项目地址。
- **零容器重建**：在飞牛「应用权限」中授权任何 NAS 文件夹后，`cmd/config_callback` 会直接更新 `authorized-mounts.json`（`native: true`），原生进程立即可访问宿主机真实路径，彻底告别容器重建。

## 本地构建命令

```bash
# 需预先安装 Pillow（pip install pillow）及放置 fnpack 可执行文件（或通过 --fnpack / FNPACK_BIN 指定）
.venv/bin/python -B deploy/fnos-native/build.py --version 1.5.0
```

产出文件位于 `.build/photojetty-native-1.5.0.fpk`。

> 注意：纯原生版与旧 Docker 过渡版 `photojettyshare` 使用独立 `appname = photojetty`，不会覆盖已有运行实例。


默认构建供手动侧载，不带商店签名。提交应用中心时，在已配置开发者证书的机器上运行：

```bash
.venv/bin/python -B deploy/fnos-native/build.py --version 1.5.0 --signed
```

测试并提交 `.build/photojetty-native-1.5.0-signed.fpk`。签名失败时构建终止，不会改用调试包。

GitHub 标签发布使用仓库 Actions Secrets `FNOS_DEVELOPER_KEY`、`FNOS_DEVELOPER_CERT`（PEM 内容）；缺少配置时不发布 FPK。非标签手动构建只产生调试制品。

## 升级复用 Python 环境

Python 运行时标识和两份依赖清单一致、且现有环境能导入运行依赖并通过 `pip check` 时，升级不联网重装；仍会同步目录授权。旧版没有环境记录，第一次升级到这个机制时会重建一次。安装输出以秒为单位标记阶段。

重建依赖或同步权限失败会恢复旧环境。回调成功后仍保留备份，直到新服务通过网关检查；启动失败时恢复旧 Python 环境，但不会自动替换已安装的应用包。若需回退，请用对应旧包及状态备份，不要删除外部归档。

## 升级前留好回退点

先停应用，让所有下载退出。保存当前版本的 FPK，离线备份**整个状态目录**（包括任务 TOML、SQLite 数据库及其伴随文件、账号会话、目录绑定和密钥）；外部挂载的 SMTP 密钥、归档卷上的原归属标记和旧清单也要分别保留。为归档卷创建只读快照。备份含机密，应只允许管理员读取。

1.5.0 首次启动会在状态目录生成 `before-asset-index-v1`，它只保存迁移涉及的配置和数据库，不是整机备份。要回退，先停新版，另外保留新版状态，再用**对应的旧包和旧状态备份**恢复到原路径，保持原卷、授权和密钥，先检查目录后再开调度。不要为回退而删除新版已经下载的照片。

### 目录绑定告警怎么处理

升级前请备份完整状态目录，特别是 `root-bindings.json` 及隐藏的绑定标记。若提示“目录绑定账本缺失或损坏”，先停服务，从**同一部署**的状态备份恢复原账本，再启动并检查目录；不要删除初始化标记、手写空列表或格式化照片盘。如果账本完好、只是磁盘归属标记不匹配，请先核对挂载的确是预期照片盘，再决定是否手动重新绑定。升级时发现旧任务已指定外部目录但没有账本，也会先要求验证原盘。
