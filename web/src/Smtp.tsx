import { MailMigration } from "./MailMigration";
import { RequestRejected } from "./apiErrors";
import { useEffect, useState, useRef } from "react";
import { KeyRound, Mail } from "lucide-react";

const testKey = "photojetty.smtp.pendingTest";
function pendingTest() {
  try {
    return sessionStorage.getItem(testKey);
  } catch {
    return null;
  }
}

export type Settings = {
  host: string;
  port: number;
  username: string;
  sender: string;
  recipient: string;
  enabled: boolean;
  tls: boolean;
  renew: boolean;
  expired: boolean;
  storage: boolean;
};
type Snapshot = {
  settings: Settings;
  version: string;
  revision: string | null;
  status: string;
  active: boolean;
  simulator: boolean;
  repair: boolean;
};
type Write = "smtp-save" | "smtp-password" | "smtp-replace";
const credential: Record<string, string> = {
  ready: "已有可解密的 SMTP 凭据。修改通知设置不会更改密码。",
  empty: "尚未设置 SMTP 密码。请在上方输入 SMTP 密码 / 授权码后直接保存。",
  key_unavailable: "邮件已停用。请挂载只读密钥；已有密码时请恢复原密钥。",
  unreadable:
    "无法解密。请先恢复原密钥；确实无法恢复时，挂载新密钥后再确认替换。",
};
const events = [
  ["renew", "会话建议续验"],
  ["expired", "账号需要重新验证"],
  ["storage", "严重任务异常（存储、引擎超时）"],
] as const;

type SmtpPreset = {
  id: string;
  label: string;
  host: string;
  port: number;
  note: string;
};

const PRESETS: SmtpPreset[] = [
  { id: "qq", label: "QQ 邮箱", host: "smtp.qq.com", port: 465, note: "在 QQ 邮箱「设置 → 账户」开启 SMTP 服务并生成 16 位授权码（非 QQ 密码），发件人须与登录邮箱一致。" },
  { id: "163", label: "163 邮箱", host: "smtp.163.com", port: 465, note: "在 163 邮箱「设置 → POP3/SMTP/IMAP」开启 SMTP 服务并获取客户端授权密码，发件人须与登录邮箱一致。" },
  { id: "foxmail", label: "Foxmail", host: "smtp.qq.com", port: 465, note: "使用 QQ/Foxmail 邮箱生成的 16 位授权码登录，发件人填写你的 @foxmail.com 地址。" },
  { id: "gmail", label: "Gmail", host: "smtp.gmail.com", port: 587, note: "需开启 Google 两步验证并生成 16 位「应用专用密码」（NAS 需可访问 Google）。" },
  { id: "outlook", label: "Outlook", host: "smtp-mail.outlook.com", port: 587, note: "适用于 @outlook.com / @live.com，建议使用应用密码或确认账号支持 SMTP AUTH。" },
  { id: "hotmail", label: "Hotmail", host: "smtp-mail.outlook.com", port: 587, note: "适用于 @hotmail.com，建议使用应用密码或确认账号支持 SMTP AUTH。" },
  { id: "icloud", label: "iCloud", host: "smtp.mail.me.com", port: 587, note: "需在 account.apple.com 生成「App 专用密码」，发件人须为 @icloud.com / @me.com。" },
  { id: "custom", label: "自定义", host: "", port: 465, note: "请手动填写 SMTP 服务器地址与端口（465 为 SSL/TLS，587 为 STARTTLS）。" },
];
export function Smtp({
  api,
  changed,
  transportEnabled = false,
}: {
  api: (op: string, data: object) => Promise<any>;
  changed: () => void;
  transportEnabled?: boolean;
}) {
  const [snapshot, set] = useState<Snapshot>();
  const [draft, edit] = useState<Settings>();
  const [expanded, setExpanded] = useState<boolean | null>(null);
  const [pickedPreset, setPickedPreset] = useState<string>("");
  const [pendingWrite, setPendingWrite] = useState<Write>();
  const [busy, wait] = useState(false);
  const [testId, track] = useState(pendingTest);
  const [volatile, setVolatile] = useState(false);
  const [missing, setMissing] = useState(false);
  const [testMessage, report] = useState("");
  const [message, tell] = useState("");
  const [error, warn] = useState("");
  const [password, setPassword] = useState("");
  const [approval, review] = useState<{ nonce: string; warning: string }>();
  const secret = useRef<HTMLInputElement>(null);
  async function perform(fn: () => Promise<void>) {
    wait(true);
    warn("");
    tell("");
    try {
      await fn();
    } catch (e) {
      const reason = e instanceof Error ? e.message : "";
      warn(
        reason.includes("输入格式")
          ? "请检查服务器、端口和邮件地址。"
          : reason.includes("登录")
            ? reason
            : "操作未完成。请重新读取设置并核对密钥、配置版本和管理员权限。",
      );
    } finally {
      wait(false);
    }
  }
  function reload() {
    if (!testId) report("");
    setPassword("");
    if (secret.current) secret.current.value = "";
    review(undefined);
    void perform(async () => {
      const s = await api("smtp-read", {});
      set(s);
      setPendingWrite(undefined);
      edit(s.settings);
    });
  }
  useEffect(() => {
    reload();
  }, []);
  if (!snapshot || !draft)
    return (
      <section>
        {error || "读取通知设置…"}
        {error && <button onClick={reload}>重新读取</button>}
      </section>
    );
  const s = snapshot;
  const revision = { version: s.version, revision: s.revision };
  const dirty = JSON.stringify(draft) !== JSON.stringify(s.settings);
  const locked = s.repair || busy || !!pendingWrite;
  const targetChanged = (value: Settings) =>
    !!(s.settings.host || s.settings.username) &&
    (value.host.toLowerCase() !== s.settings.host.toLowerCase() ||
      value.username !== s.settings.username);
  const changingTarget = targetChanged(draft);
  const needsBinding = s.status === "target_changed";
  const hasPasswordInput = password.length > 0;
  const hasValidCred = (s.status === "ready" && !changingTarget) || hasPasswordInput;
  const credBlocked = s.status === "key_unavailable" || s.status === "unreadable";
  const canSave =
    (dirty || hasPasswordInput) &&
    (!draft.enabled ||
      (Boolean(
        draft.host.trim() &&
          draft.port &&
          draft.username.trim() &&
          draft.sender.trim() &&
          draft.recipient.trim(),
      ) &&
        hasValidCred));
  function update(fields: Partial<Settings>) {
    const next = { ...draft!, ...fields };
    if (targetChanged(next) && !hasPasswordInput) next.enabled = false;
    edit(next);
    tell("");
  }
  async function reconcile(op: Write) {
    let current: Snapshot;
    try {
      current = await api("smtp-read", {});
    } catch {
      setPendingWrite(op);
      return;
    }
    changed();
    const matches = JSON.stringify(current.settings) === JSON.stringify(draft);
    if (!matches && dirty && current.version !== s.version) {
      // Keep the original version so the draft cannot overwrite a concurrent edit.
      setPendingWrite(op);
      warn("通知设置已被其他操作修改。请先复制需要保留的输入，再重新读取设置。");
      return;
    }
    setPendingWrite(undefined);
    set(current);
    if (!dirty || matches) edit(current.settings);
    if (current.repair) {
      warn("配置不可用，无法核对本次保存。");
    } else if (op === "smtp-save") {
      if (matches) tell("当前设置与提交内容一致。");
      else warn("当前设置与提交内容不同，已保留未保存的输入。");
    } else if (current.status === "ready" && current.revision !== s.revision) {
      tell("凭据版本已变化，当前密码可解密。请核对后再决定是否更改。");
    } else {
      warn("无法确认密码是否已保存。请先核对凭据状态，不会自动重新提交密码。");
    }
  }
  async function save(op: Write, fields: object) {
    if (!testId) report("");
    let result: Snapshot;
    try {
      result = await api(op, { ...revision, ...fields });
    } catch (e) {
      if (e instanceof RequestRejected) throw e;
      return reconcile(op);
    }
    set(result);
    if (op === "smtp-save") {
      edit(result.settings);
      setPassword("");
    }
    changed();
    tell(
      op === "smtp-save"
        ? "password" in fields
          ? "通知设置与 SMTP 密码已保存。"
          : "通知设置已保存。"
        : "密码已加密保存。",
    );
  }
  async function testDelivery(send: boolean) {
    const request_id = testId ?? Array.from(crypto.getRandomValues(new Uint8Array(16)),
      byte => byte.toString(16).padStart(2, "0")).join("");
    if (send) {
      try {
        sessionStorage.setItem(testKey, request_id);
        setVolatile(false);
      } catch {
        setVolatile(true);
      }
      track(request_id);
    }
    setMissing(false);
    report("");
    let result;
    try {
      result = send
        ? await api("smtp-test", { ...revision, request_id })
        : await api("smtp-test-status", { request_id });
    } catch {
      report(send ? "未收到测试回执。请核对记录，不会自动重发。" : "暂时无法读取测试记录，请稍后再核对。");
      return;
    }
    if (result.delivery === null) {
      setMissing(true);
      report("暂未查到测试记录。可再次核对，或用原编号重试。");
      return;
    }
    changed();
    if (result.delivery === "sending") {
      report("测试正在提交，请稍后再核对。");
      return;
    }
    try {
      sessionStorage.removeItem(testKey);
    } catch {
      // Storage may be blocked even though the test result is available.
      setVolatile(true);
    }
    track(null);
    report(result.delivery === "sent"
      ? (s.simulator ? "本地替身已接受测试，未发送真实邮件。" : "测试邮件已由 SMTP 服务器接收，请检查收件箱。")
      : result.delivery === "unknown"
        ? "投递结果不明，不会自动重发。请查看发送记录。"
        : (result.error || "测试提交失败，请检查服务器、端口与授权码。"));
  }
  const field = (
    key: "host" | "sender" | "recipient" | "username",
    label: string,
    type = "text",
  ) => (
    <label>
      {label}
      <input
        type={type}
        autoComplete="off"
        value={draft[key]}
        onChange={(e) => update({ [key]: e.target.value })}
      />
    </label>
  );
  const isExpanded =
    expanded ??
    Boolean(
      s.settings.enabled ||
        s.settings.host ||
        s.repair ||
        s.status === "unreadable" ||
        pendingWrite ||
        approval ||
        testId,
    );
  return (
    <section className="smtp">
      <div className="notice-head">
        <div>
          <h2 className="row" style={{ gap: 8 }}>
            <Mail size={19} />
            邮件通知（SMTP）
            <span className={`pill ${s.active ? "ok" : "muted"}`}>
              {s.active ? "已启用" : "未启用"}
            </span>
          </h2>
          <small style={{ marginTop: 4 }}>
            {s.simulator
              ? "本地模拟模式，不向外发送邮件。"
              : transportEnabled
                ? "已接入 STARTTLS 邮件投递服务，保存凭据并启用后可发送真实告警邮件。"
                : "当前未连接投递服务，仅保存配置。"}
          </small>
        </div>
        <button className="light btn-sm" disabled={busy || !!approval || (!!pendingWrite && !error)} onClick={reload}>
          重新读取
        </button>
      </div>
      <label className="patch-card" style={{ marginBottom: isExpanded ? 14 : 0 }}>
        <input
          type="checkbox"
          checked={isExpanded}
          onChange={(e) => setExpanded(e.target.checked)}
        />
        <div>
          <strong>配置 SMTP 邮件通知</strong>
          <small>勾选后展开服务器、加密方式、收发件人、通知类型及密码设置</small>
        </div>
        <span className={`pill ${isExpanded ? "info" : "muted"}`}>
          {isExpanded ? "已展开" : "已折叠"}
        </span>
      </label>
      {isExpanded && (
      <div style={{ marginTop: 14 }}>
      {s.repair && (
        <p role="alert">SMTP 配置无效，请修复 smtp.toml 后重新读取。</p>
      )}
      {!locked && !approval && !dirty && (
        <MailMigration api={api} apply={(settings) => {
          if (secret.current) secret.current.value = "";
          edit(settings);
          warn("");
          tell("已填入通知草稿，请核对后保存。");
        }} />
      )}
      <fieldset disabled={locked || !!approval}>
        <div className="preset-section">
          <small style={{ marginBottom: 6 }}>常用邮箱一键预设（选择后只需输入邮箱账号与授权码）</small>
          <div className="preset-grid" role="group" aria-label="常用邮箱预设">
            {(() => {
              const addr = (draft.username || draft.sender || "").toLowerCase();
              const inferredPreset = (() => {
                if (pickedPreset) {
                  const p = PRESETS.find((x) => x.id === pickedPreset);
                  if (p && p.id !== "custom" && draft.host.toLowerCase() === p.host.toLowerCase() && draft.port === p.port) {
                    return p.id;
                  }
                }
                const matches = PRESETS.filter(
                  (p) => p.id !== "custom" && draft.host.toLowerCase() === p.host.toLowerCase() && draft.port === p.port,
                );
                if (matches.length <= 1) return matches[0]?.id ?? "";
                if (matches.some((m) => m.id === "foxmail") && addr.endsWith("@foxmail.com")) return "foxmail";
                if (matches.some((m) => m.id === "hotmail") && addr.endsWith("@hotmail.com")) return "hotmail";
                return matches[0].id;
              })();
              return PRESETS.map((p) => (
                <button
                  key={p.id}
                  type="button"
                  className={`preset-btn ${inferredPreset === p.id ? "active" : ""}`}
                  onClick={() => {
                    setPickedPreset(p.id);
                    if (p.id !== "custom") {
                      update({ host: p.host, port: p.port, tls: true });
                    }
                  }}
                >
                  {p.label}
                </button>
              ));
            })()}
          </div>
          {(() => {
            const addr = (draft.username || draft.sender || "").toLowerCase();
            const matches = PRESETS.filter(
              (p) => p.id !== "custom" && draft.host.toLowerCase() === p.host.toLowerCase() && draft.port === p.port,
            );
            const matched =
              (pickedPreset && matches.find((m) => m.id === pickedPreset)) ||
              (matches.length > 1 && addr.endsWith("@foxmail.com") && matches.find((m) => m.id === "foxmail")) ||
              (matches.length > 1 && addr.endsWith("@hotmail.com") && matches.find((m) => m.id === "hotmail")) ||
              matches[0];
            return matched ? <p className="preset-tip">{matched.note}</p> : null;
          })()}
        </div>
        <div className="smtp-fields">
          {field("host", "SMTP 服务器")}
          <label>
            端口
            <input
              type="number"
              min="1"
              max="65535"
              value={draft.port || ""}
              onChange={(e) => update({ port: Number(e.target.value) })}
            />
          </label>
          <label>
            邮箱账号（SMTP 用户名）
            <input
              type="text"
              autoComplete="off"
              placeholder="name@qq.com"
              value={draft.username}
              onChange={(e) => {
                const nextUser = e.target.value;
                const oldUser = draft.username;
                const patch: Partial<Settings> = { username: nextUser };
                if (!draft.sender || draft.sender === oldUser) patch.sender = nextUser;
                if (!draft.recipient || draft.recipient === oldUser) patch.recipient = nextUser;
                update(patch);
              }}
            />
          </label>
          <label>
            连接安全
            <select disabled value="tls">
              <option value="tls">
                {draft.port === 465 ? "SSL/TLS 加密（端口 465）" : `STARTTLS 加密（端口 ${draft.port || 587}）`}
              </option>
            </select>
          </label>
          <label>
            SMTP 密码 / 授权码
            <input
              type="password"
              autoComplete="new-password"
              maxLength={4096}
              disabled={locked || !!approval || credBlocked}
              placeholder={
                credBlocked
                  ? "当前密钥不可用，请先查看下方提示"
                  : s.status === "ready"
                    ? "已保存（留空则保持原密码不变）"
                    : "请输入 SMTP 密码或授权码"
              }
              value={password}
              onChange={(e) => {
                setPassword(e.target.value);
                tell("");
              }}
            />
          </label>
          {field("sender", "发件人（通常与邮箱账号一致）", "email")}
          <label>
            接收告警的邮箱（多个用逗号分隔）
            <input
              type="text"
              autoComplete="off"
              placeholder="a@example.com, b@example.com"
              value={draft.recipient}
              onChange={(e) => update({ recipient: e.target.value })}
            />
          </label>
        </div>
        {changingTarget && !hasPasswordInput && (
          <p role="alert">更换服务器或用户名后，请同时在上方填入新的 SMTP 密码 / 授权码后再保存。</p>
        )}
        {needsBinding && !changingTarget && !hasPasswordInput && (
          <p role="alert">凭据与当前服务器不匹配或缺少绑定记录，请重新在上方输入密码 / 授权码并保存。</p>
        )}
        <label className="row">
          <input
            type="checkbox"
            checked={draft.enabled}
            disabled={(!draft.enabled && !hasValidCred) || credBlocked}
            onChange={(e) => update({ enabled: e.target.checked })}
          />
          启用邮件通知
        </label>
        <div className="smtp-actions">
          {events.map(([key, name]) => (
            <label className="row" key={key}>
              <input
                type="checkbox"
                checked={draft[key]}
                onChange={(e) => update({ [key]: e.target.checked })}
              />
              {name}
            </label>
          ))}
        </div>
        <div className="smtp-actions">
          <button
            disabled={!canSave}
            onClick={() =>
              perform(() =>
                save(
                  "smtp-save",
                  password ? { settings: draft, password } : { settings: draft },
                ),
              )
            }
          >
            保存通知设置
          </button>
          {(s.simulator || transportEnabled) && (!testId || missing) && (
            <button className="light" disabled={!s.active || dirty || hasPasswordInput}
              onClick={() => perform(() => testDelivery(true))}>
              {missing ? "用原编号重试" : s.simulator ? "本地投递测试" : "发送测试邮件"}
            </button>
          )}
        </div>
      </fieldset>
      {(testMessage || testId) && (
        <p
          role="status"
          className={
            testMessage.includes("失败") || testMessage.includes("错误") || testMessage.includes("超时")
              ? "inline-error"
              : "status-note ok"
          }
          style={{ marginTop: 10 }}
        >
          {testMessage || "上次测试尚未核对，读取记录不会发送邮件。"}
        </p>
      )}
      {testId && volatile && <p role="alert">浏览器未保存测试编号，请在离开本页前核对记录。</p>}
      {testId && (
        <button className="light" disabled={busy || !!pendingWrite}
          onClick={() => perform(() => testDelivery(false))}>
          核对测试记录
        </button>
      )}
      {(credBlocked || approval) && (
        <>
          <hr />
          <h2>
            <KeyRound size={19} />
            SMTP 密钥异常恢复
          </h2>
          <p>{credential[s.status] || "凭据目录或文件权限异常，已停用邮件。"}</p>
          {s.status === "unreadable" && !approval && (
            <button
              disabled={locked || dirty}
              onClick={() =>
                perform(async () => review(await api("smtp-review", revision)))
              }
            >
              检查替换条件
            </button>
          )}
          {approval && (
            <>
              <p role="alert">{approval.warning}</p>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  const input = secret.current!;
                  const nextPw = input.value;
                  input.value = "";
                  const grant = approval;
                  review(undefined);
                  void perform(() =>
                    save("smtp-replace", {
                      password: nextPw,
                      nonce: grant.nonce,
                      confirmed: true,
                    }),
                  );
                }}
              >
                <label>
                  新 SMTP 密码
                  <input
                    ref={secret}
                    type="password"
                    autoComplete="new-password"
                    required
                    maxLength={4096}
                    disabled={locked || changingTarget}
                  />
                </label>
                <div className="smtp-actions">
                  <button
                    type="button"
                    className="light"
                    onClick={() => {
                      secret.current!.value = "";
                      review(undefined);
                      void perform(async () => {
                        await api("smtp-cancel", { ...revision, nonce: approval.nonce });
                      });
                    }}
                  >
                    取消
                  </button>
                  <button disabled={locked || changingTarget}>
                    确认弃用旧凭据并替换
                  </button>
                </div>
              </form>
            </>
          )}
        </>
      )}
      {pendingWrite && !error && (
        <>
          <p role="alert">未收到保存确认。核对只读取当前状态，不会再次提交。</p>
          <button className="light" disabled={busy}
            onClick={() => perform(() => reconcile(pendingWrite))}>
            核对保存结果
          </button>
        </>
      )}
      {error && <p role="alert">{error}</p>}
      {message && <p role="status">{message}</p>}
      </div>
      )}
    </section>
  );
}
