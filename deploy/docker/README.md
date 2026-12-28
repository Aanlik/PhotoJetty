# PhotoJetty 通用 Docker 部署指南

适用于群晖（Synology）、威联通（QNAP）、Unraid、极空间及任意 Linux 主机（支持 `amd64` / `arm64`）。

## 快速启动

```bash
cd deploy/docker
# 默认使用命名卷（photojetty_state / photojetty_archive），自动具备 1000:1000 权限
docker compose up -d --build
# 首次启动后初始化管理员密码（也可提前取消注释 PHOTOJETTY_ADMIN_PASSWORD）
docker compose exec photojetty python -m app.admin
```

启动后局域网访问 `http://<NAS-IP>:8080`（默认开启 `PHOTOJETTY_ALLOW_HTTP=1`，仅建议可信内网使用；公网请置于 HTTPS 反向代理后并配置 `PHOTOJETTY_TRUSTED_PROXY` 与 `PHOTOJETTY_EXTERNAL_ORIGIN`）。

## 常用配置说明
- **用户权限与宿主机挂载**：默认命名卷开箱即用；如改用宿主机目录 bind mount（`./state`、`./archive`），请先 `mkdir -p state archive && chown 1000:1000 state archive` 以匹配 `user: "1000:1000"`。
- **管理员初始化**：
  - 方式一（推荐）：启动后执行 `docker compose exec photojetty python -m app.admin`。
  - 方式二：取消注释 `PHOTOJETTY_ADMIN_PASSWORD`（至少 8 位），初始化完成后务必删除或注释。
- **多照片根目录**：额外挂载到 `/mnt/nas/<名称>` 并将其路径写入 `PHOTOJETTY_EXTRA_ROOTS`（冒号分隔，禁止符号链接与路径穿越）。
- **SMTP 加密密钥**（可选）：在本目录执行 `sudo sh ./create-smtp-key.sh`（已有密钥保留；UID/GID 为 1000:1000，权限 0400），并在 `volumes` 中只读挂载到 `/run/secrets/photojetty-smtp:ro`。
- **日志与通知保留天数**：登录后前往「系统设置 → 存储与清理 → 日志与通知保留周期」自定义（1–365 天，默认 30 天）。
