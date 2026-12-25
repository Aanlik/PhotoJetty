# PhotoJetty 飞牛纯原生版（免 Docker）

使用 `fnpack create --template native` 构建，**不包含 Docker 镜像、不打包 Python 本体**。

## 特点
- **依赖官方运行时**：`manifest` 声明 `install_dep_apps = python312`，由飞牛应用中心引导安装 `Python 3.12`（启动时自动回退系统 `python3`）。
- **极致轻量化**：`.fpk` 安装包仅包含 PhotoJetty 后端、前端构建产物及内置 `icloudpd` 引擎源码（约 `0.5 MB`），首次安装/升级时在 `${TRIM_PKGVAR}/venv` 内自动安装 Python 依赖（支持清华镜像源兜底）。
- **零多余默认目录**：不再自动创建 `PhotoJetty-V1` 默认共享文件夹；新装后网页会给出清晰的「应用权限」目录授权引导。
- **内置更新检查**：在「系统设置 → 版本与更新」中直接检查 GitHub Releases 最新版本、预览更新说明并提供 `.fpk` 直接下载链接与项目地址。
- **零容器重建**：在飞牛「应用权限」中授权任何 NAS 文件夹后，`cmd/config_callback` 会直接更新 `authorized-mounts.json`（`native: true`），原生进程立即可访问宿主机真实路径，彻底告别容器重建。

## 本地构建命令

```bash
# 需预先安装 Pillow（pip install pillow）及放置 fnpack 可执行文件（或通过 --fnpack / FNPACK_BIN 指定）
.venv/bin/python -B deploy/fnos-native/build.py --version 1.2.0
```

产出文件位于 `.build/photojetty-native-1.2.0.fpk`。

> 注意：纯原生版与旧 Docker 过渡版 `photojettyshare` 使用独立 `appname = photojetty`，不会覆盖已有运行实例。
