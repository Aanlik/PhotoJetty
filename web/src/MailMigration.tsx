import { useState } from "react";
import { parse } from "smol-toml";
import type { Settings } from "./Smtp";

const names = new Set([
  "smtp_host",
  "smtp_port",
  "smtp_username",
  "notification_email_from",
  "notification_email",
  "smtp_no_tls",
]);
type Preview = { settings: Settings; tls_warning: boolean };

async function extract(file: File) {
  if (file.size > 8192) throw Error();
  const text = new TextDecoder("utf-8", { fatal: true }).decode(
    await file.arrayBuffer(),
  );
  const doc = parse(text, { maxDepth: 20 });
  const fields: Record<string, string | number | boolean> = {};
  for (const section of [doc, doc.icloudpd, doc.notifications]) {
    if (section === undefined) continue;
    if (!section || typeof section !== "object" || Array.isArray(section))
      throw Error();
    for (const [key, value] of Object.entries(section)) {
      const name = key.replaceAll("-", "_");
      if (!names.has(name)) continue;
      if (
        Object.hasOwn(fields, name) ||
        (typeof value !== "string" &&
          typeof value !== "number" &&
          typeof value !== "boolean")
      )
        throw Error();
      fields[name] = value;
    }
  }
  return fields;
}

export function MailMigration({
  api,
  apply,
}: {
  api: (op: string, data: object) => Promise<Preview>;
  apply: (settings: Settings) => void;
}) {
  const [preview, show] = useState<Preview>();
  const [busy, wait] = useState(false);
  const [error, warn] = useState("");
  const [accepted, accept] = useState(false);
  async function read(file: File) {
    show(undefined);
    accept(false);
    warn("");
    wait(true);
    try {
      const fields = await extract(file);
      if (!Object.keys(fields).length) throw Error();
      show(await api("smtp-preview", { fields }));
    } catch {
      warn(
        "无法识别邮件字段。请检查连接、TOML 格式和重复字段，文件不超过 8 KiB。",
      );
    } finally {
      wait(false);
    }
  }
  const s = preview?.settings;
  return (
    <details className="smtp-migration">
      <summary>迁移旧邮件设置</summary>
      <p>
        在浏览器中读取 TOML 顶层、[icloudpd] 或 [notifications]
        的邮件字段。密码和脚本不会上传。
      </p>
      <label className="mail-picker">
        {preview ? "重新选择 TOML 文件" : "选择旧配置文件（TOML）"}
        <input
          type="file"
          aria-label="旧配置文件（TOML）"
          accept=".toml"
          disabled={busy}
          onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = "";
            if (file) void read(file);
          }}
        />
      </label>
      {busy && <small>正在核对邮件字段…</small>}
      {error && <p role="alert">{error}</p>}
      {preview && s && (
        <>
          <dl>
            <dt>服务器</dt>
            <dd>{s.host || "待填写"}</dd>
            <dt>端口</dt>
            <dd>{s.port}</dd>
            <dt>用户名</dt>
            <dd>{s.username || "待填写"}</dd>
            <dt>发件人</dt>
            <dd>{s.sender || "待填写"}</dd>
            <dt>收件人</dt>
            <dd>{s.recipient || "待填写"}</dd>
          </dl>
          {preview.tls_warning ? (
            <>
              <p role="alert">
                旧配置关闭了 TLS。仅支持加密连接，请核对服务器和端口。
              </p>
              <label className="row">
                <input
                  type="checkbox"
                  checked={accepted}
                  onChange={(e) => accept(e.target.checked)}
                />
                改用 TLS 加密连接
              </label>
            </>
          ) : (
            <p>连接安全：TLS 加密</p>
          )}
          <p>
            保存后将关闭邮件通知和所有订阅。现有密码不变，请在启用前核对服务器并单独录入密码。
          </p>
          <button
            disabled={preview.tls_warning && !accepted}
            onClick={() => apply(s)}
          >
            填入通知草稿
          </button>
        </>
      )}
    </details>
  );
}
