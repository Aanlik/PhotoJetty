import { gatewaySignal, rejectGatewayAccess } from "./gatewayAccess";
import { NoticeNotFound, RequestRejected } from "./apiErrors";
import { ImportPreview, type ImportDraft } from "./ImportPreview";
import {
  AdvancedSettingsPanel,
  cleanAdvanced,
  destructiveSummary,
  type Advanced,
  type DiscoveryInfo,
} from "./AdvancedSettings";
import { RunLogsPanel, type RunSummary } from "./RunLogsPanel";
import { RetentionCard } from "./RetentionCard";
import { UpdateCard } from "./UpdateCard";
import { TrialCleanupPanel } from "./TrialCleanupPanel";
import { OtpInput } from "./OtpInput";
import { DirectoryPicker, fmtGB, type ArchivePermission } from "./DirectoryPicker";
import { BrandLogo } from "./BrandLogo";
import { ScheduleFields, PlanSummary, type Rule, type Plan } from "./Schedule";
import { Smtp } from "./Smtp";
import { Notices, type Detail } from "./Notices";
import { Events } from "./Events";
import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  Waves,
  LayoutDashboard,
  UserRound,
  History,
  Settings,
  LogOut,
  HardDrive,
  ArrowRight,
  Image,
  ShieldCheck,
  FolderOpen,
  Plus,
  ArrowLeft,
  AlertTriangle,
  CheckCircle2,
  Clock,
  Trash2,
} from "lucide-react";
import "./style.css";

const gateway = import.meta.env.MODE === "gateway";
const pages = ["概览", "Apple 账号", "运行日志", "系统设置"];
const icons = [LayoutDashboard, UserRound, History, Settings];
const stages: Record<string, string> = {
  completed: "运行结束",
  failed: "运行失败",
  launch_failed: "启动失败，未执行",
  event_write_failed: "运行日志写入失败，已中止",
  storage_lost: "存储不可用",
  interrupted: "意外中断",
  cancelled: "已中止",
  timeout: "等待超时",
  needs_auth: "需要重新认证",
  unknown: "状态未知",
  network: "网络异常",
  service: "服务异常",
  limited: "请求受限",
  empty: "样本无新增，原因未知",
  incomplete: "部分文件不完整",
  running: "进行中",
  password: "等待密码",
  code: "等待验证码",
};
type Task = {
  display_name?: string;
  archive_root?: string;
  email: string;
  folder: string;
  region: string;
  videos: boolean;
  bounded_retry?: boolean;
  advanced?: Advanced;
};
type Run = {
  account?: string;
  region?: string;
  task_id?: string | null;
  account_id?: string | null;
  action: string;
  id: string;
  stage: string;
  cancelling?: boolean;
  scheduled?: boolean;
  needs_review?: boolean;
  started: number;
  files: number | null;
  summary?: RunSummary | null;
};
type State = {
  id?: string;
  others?: Record<
    string,
    Pick<
      State,
      | "recent"
      | "version"
      | "linked"
      | "task"
      | "schedule"
      | "repair"
      | "taskAlias"
      | "taskName"
      | "accountAlias"
      | "reminder"
    >
  >;
  taskAlias?: string;
  taskName?: string;
  accountAlias?: string | null;
  reminder?: "normal" | "renew" | "late" | "no_baseline" | "expired" | null;
  manual: boolean;
  login: boolean;
  initialized: boolean;
  storage: boolean;
  archiveLabel?: string;
  archiveRoots?: Record<
    string,
    {
      label: string;
      host_path: string;
      ok?: boolean;
      writable?: boolean;
      free_bytes?: number;
      total_bytes?: number;
      reason?: string | null;
    }
  >;
  retention?: { log_retention_days: number; notice_retention_days: number };
  appVersion?: string;
  nativeHost?: boolean;
  noDefaultShare?: boolean;
  jpegPatchAvailable?: boolean;
  schedulerEnabled?: boolean;
  smtpTransportEnabled?: boolean;
  discovery?: DiscoveryInfo | null;
  writeBlocked?: boolean;
  boundedRetryAvailable?: boolean;
  task: Task | null;
  schedule?: Plan | null;
  version: string;
  repair: boolean;
  unsupportedRetry?: boolean;
  linked: boolean;
  active: Run | null;
  history: Run[];
  recent?: Run[];
};
function archiveLabel(s: State) {
  return s.archiveLabel;
}

function taskStorageInfo(s: State, t: Task) {
  const rootId = t.archive_root || "default";
  const meta = s.archiveRoots?.[rootId];
  const basePath = meta?.host_path
    ? meta.host_path
    : t.archive_root
      ? `/mnt/nas/${t.archive_root}`
      : archiveLabel(s)?.split("（")[0] || "PhotoJetty-V1";
  const ok =
    meta?.ok !== undefined
      ? meta.ok
      : rootId !== "default" && s.archiveRoots
        ? false
        : s.storage;
  return {
    rootLabel: meta?.label || (archiveLabel(s)?.split("（")[0] || "PhotoJetty-V1"),
    fullPath: `${basePath.replace(/\/$/, "")}/${t.folder}`,
    ok,
  };
}

function StorageLocation({ state, folder, draft = false }: {
  state: State;
  folder?: string;
  draft?: boolean;
}) {
  const label = archiveLabel(state);
  return (
    <dl className="storage-location">
      <dt>{label ? "安装时选择" : "容器挂载点"}</dt>
      <dd>{label ?? "/archive"}</dd>
      <dt>挂载状态</dt>
      <dd className={state.storage ? "mount-ready" : "mount-failed"}>
        {state.storage ? "检查通过" : "挂载不可用"}
      </dd>
      <dt>{draft ? "预览子目录" : "当前任务子目录"}</dt>
      <dd>{folder || (state.repair ? "配置不可用" : "尚未设置")}</dd>
    </dl>
  );
}

const brand = (
  <strong>
    <BrandLogo size={28} />
    PhotoJetty
  </strong>
);
class DraftConflict extends Error {}
class AlreadyEnded extends RequestRejected {}
class SavedWithoutSchedule extends Error {
  constructor(readonly taskId: string) {
    super();
  }
}
const taskWrites = ["save", "import-save", "task-add"];
let pendingSaves = 0;
async function api(op: string, data?: object) {
  const saving = gateway && (taskWrites.includes(op) ||
    ["smtp-save", "smtp-password", "smtp-replace"].includes(op));
  if (saving) pendingSaves++;
  try {
    return await request(op, data);
  } finally {
    if (saving) pendingSaves--;
  }
}

async function request(op: string, data?: object) {
  if (gatewaySignal.aborted) throw new RequestRejected(gatewaySignal.reason);
  const res = await fetch(
    import.meta.env.BASE_URL + "api/" + op,
    data
      ? {
          signal: gatewaySignal,
          method: "POST",
          headers: { "Content-Type": "application/json", "X-PhotoJetty": "1" },
          body: JSON.stringify(data),
        }
      : { signal: gatewaySignal },
  );
  if (gateway) {
    // A disabled preview operation also returns 403. Verify the session
    // with a read, never by retrying a write.
    if (op !== "state" && res.status === 403) {
      const state = await fetch(import.meta.env.BASE_URL + "api/state", {
        signal: AbortSignal.any([gatewaySignal, AbortSignal.timeout(5000)]),
        cache: "no-store",
      }).catch(() => null);
      if (state) rejectGatewayAccess(state, "application/json");
    } else {
      rejectGatewayAccess(res, "application/json");
    }
    if (gatewaySignal.aborted) throw new RequestRejected(gatewaySignal.reason);
  }
  if (res.status === 404 && op === "notice-detail") throw new NoticeNotFound();
  if (res.status === 409 && taskWrites.includes(op))
    throw new DraftConflict("未保存。请核对目录占用、计划状态和当前运行。");
  if (res.status === 503 && taskWrites.includes(op)) {
    const body = await res.json().catch(() => null);
    if (
      body?.error === "schedule_sync" &&
      /^(primary|[a-f0-9]{32})$/.test(body.id)
    )
      throw new SavedWithoutSchedule(body.id);
  }
  if (res.status === 503 && (op === "start" || op === "manual")) {
    const body = await res.json().catch(() => null);
    if (body?.error === "launch_failed")
      throw new RequestRejected("任务未启动，引擎未执行。请稍后重试。");
  }
  if (op === "cancel" && res.status === 409) throw new AlreadyEnded();
  if (!res.ok && op === "import-preview") {
    if (res.status === 413) throw Error("请求超过 8 KiB，请拆分后再试。");
    if (res.status === 422)
      throw Error(
        (await res.json()).error === "credentials"
          ? "请先移除密码、验证码和会话字段。"
          : "无法识别此 TOML，请检查语法和任务字段。",
      );
  }
  if (!res.ok) {
    const Failure = res.status >= 500 ? Error : RequestRejected;
    throw new Failure(
      (
        {
          401: gateway ? "请从飞牛重新打开应用" : "登录已失效或密码错误",
          409: "任务或配置已变化，请刷新后重试",
          422: "请检查邮箱、目录名或输入格式",
          429: "尝试过于频繁，请稍后重试",
          503: "服务暂不可用，请检查运行记录和状态卷。",
          403: "操作未开放或连接不安全",
        } as Record<number, string>
      )[res.status] || "服务暂不可用",
    );
  }
  return res.json();
}
function Draft({
  s,
  refresh,
  rechecking,
  save,
  add,
  imported,
  cancel,
  busy,
}: {
  refresh: () => Promise<boolean>;
  rechecking: boolean;
  add?: (task: Task, v: string, schedule: Rule) => void;
  imported?: ImportDraft;
  cancel?: () => void;
  busy?: boolean;
  s: State;
  save: (task: Task, v: string, schedule: Rule) => void;
}) {
  const [task, set] = useState<ImportDraft["task"]>(
    imported?.task ||
      s.task || { display_name: "", email: "", folder: "", region: "com", videos: false },
  );
  const [showDirPicker, setShowDirPicker] = useState(false);
  const [dirPerm, setDirPerm] = useState<ArchivePermission | null>(null);
  const [checkingPerm, setCheckingPerm] = useState(false);
  const permReqIdRef = useRef(0);
  async function checkLocalPerm(rootOverride?: string) {
    const reqId = ++permReqIdRef.current;
    setCheckingPerm(true);
    try {
      const res = await api("archive-dirs", { root: rootOverride ?? (task.archive_root || "default") });
      if (reqId !== permReqIdRef.current) return;
      if (res.permission) setDirPerm(res.permission);
      if (typeof res.currentRoot === "string" && res.currentRoot && res.currentRoot !== "default" && !task.archive_root) {
        set((prev) => (prev.archive_root ? prev : { ...prev, archive_root: res.currentRoot }));
      }
    } catch {
      if (reqId !== permReqIdRef.current) return;
      setDirPerm({
        ok: false,
        writable: false,
        free_bytes: 0,
        total_bytes: 0,
        reason: "无法访问本地存储目录，请检查容器挂载与读写权限。",
      });
    } finally {
      if (reqId === permReqIdRef.current) setCheckingPerm(false);
    }
  }
  useEffect(() => {
    void checkLocalPerm(task.archive_root || "default");
  }, [task.archive_root]);
  const [v, updateVersion] = useState(imported?.version ?? s.version);
  const [confirmed, confirm] = useState(false);
  const stale = v !== s.version;
  const replacing = !!imported && !!s.task && !imported.blank;
  const sourcePending = !!s.schedule?.pending;
  const adding =
    !!imported?.blank || (replacing && (!confirmed || sourcePending));
  const incomplete = task.videos === null || !task.region || !task.folder;
  const blocked =
    incomplete ||
    stale ||
    !!busy ||
    !!s.active ||
    (replacing && (!confirmed || sourcePending));
  const [schedule, change] = useState<Rule>(
    imported?.schedule ?? s.schedule?.rule ?? { mode: "manual" },
  );
  const [result, preview] = useState<{
    path: string;
    schedule: Plan;
    directory_conflict: boolean;
    occupied: boolean;
    current_folder: boolean;
    folders?: string[];
    scope?: string;
    advanced_options?: string[];
  }>();
  function stripVideoAdvanced(adv?: Advanced): Advanced | undefined {
    if (!adv) return adv;
    const {
      live_photo_size: _a,
      live_photo_directory: _b,
      live_photo_mov_filename_policy: _c,
      video_directory: _d,
      skip_photos: _e,
      skip_live_photos: _f,
      ...rest
    } = adv;
    return rest;
  }
  function outgoingTask(raw: ImportDraft["task"]) {
    const cleaned = cleanAdvanced(raw.advanced);
    const hasExisting = !!s.task?.advanced;
    const hasNext = Object.keys(cleaned).length > 0;
    const { advanced: _ignored, display_name: rawName, archive_root: rawRoot, ...base } = raw;
    const trimmedName = rawName?.trim();
    const withMeta = {
      ...base,
      ...(trimmedName ? { display_name: trimmedName } : {}),
      ...(rawRoot ? { archive_root: rawRoot } : {}),
    };
    if (hasNext || (hasExisting && !adding)) {
      return { ...withMeta, advanced: cleaned };
    }
    return withMeta;
  }
  const directoryConflict =
    result?.occupied ||
    (imported?.blank && result?.current_folder) ||
    (!!imported && result?.directory_conflict);
  const [problem, setProblem] = useState("");
  useEffect(() => {
    let ok = true;
    preview(undefined);
    if (s.repair || rechecking) return;
    if (stale) {
      setProblem("请先核对最新配置。");
      return;
    }
    if (incomplete) {
      setProblem("请补全服务区域、备份子目录和媒体范围。");
      return;
    }
    setProblem("");
    const timer = setTimeout(
      () =>
        api("preview", {
          task: outgoingTask(task),
          schedule,
          task_id: s.id,
          ...(adding ? { intent: "add" } : {}),
        })
          .then((r) => {
            if (ok) preview(r);
          })
          .catch(() => {
            if (ok)
              setProblem(
                "请检查邮箱、目录名和计划格式。固定时刻需填写有效时区。",
              );
          }),
      200,
    );
    return () => {
      ok = false;
      clearTimeout(timer);
    };
  }, [
    task,
    schedule,
    s.id,
    adding,
    sourcePending,
    v,
    stale,
    s.repair,
    rechecking,
  ]);
  async function review(keep: boolean) {
    if (!(await refresh())) return;
    if (!keep && s.task) {
      set(s.task);
      change(s.schedule?.rule ?? { mode: "manual" });
    }
    confirm(false);
    preview(undefined);
    updateVersion(s.version);
  }
  function confirmDestructiveSave(): boolean {
    const dangerItems = destructiveSummary(task.advanced);
    if (dangerItems.length === 0) return true;
    return window.confirm(
      `高危参数保存确认：\n\n当前任务启用了以下可能删除/隔离照片的高危选项：\n- ${dangerItems.join("\n- ")}\n\n确定要保存吗？`,
    );
  }
  return (
    <form
      className="task-editor-layout"
      onSubmit={(e) => {
        e.preventDefault();
        if (
          !blocked &&
          !directoryConflict &&
          result?.path &&
          !result.schedule?.pending &&
          task.videos !== null &&
          confirmDestructiveSave()
        ) {
          save({ ...outgoingTask(task), videos: task.videos }, v, schedule);
        }
      }}
    >
      <div className="editor-main">
        <section className="step-card">
          <div className="step-head">
            <span className="step-badge">1</span>
            <div>
              <h2>{imported?.blank ? "新增 Apple 账号与任务" : imported ? "导入配置草稿" : "基本信息与 Apple 账号"}</h2>
              <small>
                {imported?.policy
                  ? `来自 ${imported.policy}，请补充新目录与媒体范围`
                  : "给任务起一个清晰的名字，方便管理多个账号或相册"}
              </small>
            </div>
          </div>
          <div className="form-grid-2">
            <label>
              任务名称（自定义）
              <input
                type="text"
                maxLength={64}
                placeholder="例如：家庭相册、个人日常照片"
                value={task.display_name ?? ""}
                onChange={(e) => set({ ...task, display_name: e.target.value })}
              />
            </label>
            <label>
              服务区域
              <select
                required
                value={task.region}
                onChange={(e) => set({ ...task, region: e.target.value })}
              >
                {(imported?.policy || imported?.blank) && (
                  <option value="">请选择区域</option>
                )}
                <option value="com">国际区 · iCloud.com</option>
                <option value="cn">中国大陆 · iCloud.com.cn</option>
              </select>
            </label>
          </div>
          <label>
            Apple 账号邮箱
            <input
              type="email"
              required
              placeholder="name@example.com"
              value={task.email}
              onChange={(e) => set({ ...task, email: e.target.value })}
            />
          </label>
        </section>

        <section className="step-card">
          <div className="step-head">
            <span className="step-badge">2</span>
            <div style={{ flex: 1 }}>
              <h2>NAS 本地目录与权限检查</h2>
              <small>
                {s.noDefaultShare && Object.keys(s.archiveRoots ?? {}).length === 0 ? (
                  "尚未授权任何 NAS 目录，请先在飞牛「应用权限」中添加可读写文件夹"
                ) : (
                  <>
                    照片将保存到{" "}
                    <code>
                      {(task.archive_root
                        ? s.archiveRoots?.[task.archive_root]?.host_path || s.archiveRoots?.[task.archive_root]?.label
                        : s.archiveRoots?.default?.host_path || archiveLabel(s)) || "待选择授权目录"}
                    </code>{" "}
                    下的指定子目录
                  </>
                )}
              </small>
            </div>
            <button
              type="button"
              className="btn-ghost btn-sm"
              disabled={checkingPerm}
              onClick={() => void checkLocalPerm()}
            >
              {checkingPerm ? "检测中…" : "重新检测权限"}
            </button>
          </div>

          {s.noDefaultShare && Object.keys(s.archiveRoots ?? {}).length === 0 && (
            <div className="auth-guide" style={{ marginBottom: 12 }}>
              <h3>目录授权引导</h3>
              <ol className="auth-steps">
                <li>打开飞牛「应用中心」→「PhotoJetty」→「应用权限」；</li>
                <li>在「可访问文件夹」中添加照片存放目录并设为「读写」；</li>
                <li>保存后点击右上角「重新检测权限」即可选择子目录。</li>
              </ol>
            </div>
          )}

          {dirPerm && (
            <div className={`perm-banner ${dirPerm.ok ? "ok" : "bad"}`}>
              {dirPerm.ok ? <CheckCircle2 size={16} /> : <AlertTriangle size={16} />}
              <div>
                <strong>
                  {dirPerm.ok
                    ? "本地目录权限正常 · 可读写"
                    : "本地目录权限异常，暂无法备份"}
                </strong>
                <small>
                  {dirPerm.ok
                    ? `可用空间 ${fmtGB(dirPerm.free_bytes)} / 总计 ${fmtGB(dirPerm.total_bytes)}`
                    : dirPerm.reason || "请检查飞牛应用设置中的目录读写权限与挂载状态。"}
                </small>
              </div>
            </div>
          )}

          <label>
            子目录名称
            <div className="dir-input-row">
              <div className="prefix-input">
                <span className="prefix-tag">
                  {(task.archive_root
                    ? s.archiveRoots?.[task.archive_root]?.host_path || s.archiveRoots?.[task.archive_root]?.label
                    : s.archiveRoots?.default?.host_path || archiveLabel(s)?.split("（")[0]) || "PhotoJetty-V1"}/
                </span>
                <input
                  required
                  placeholder="选择或新建子目录"
                  value={task.folder}
                  onChange={(e) => set({ ...task, folder: e.target.value })}
                />
              </div>
              <button
                type="button"
                className="btn-ghost"
                onClick={() => setShowDirPicker(true)}
              >
                <FolderOpen size={15} /> 选择 / 新建目录
              </button>
            </div>
          </label>
          <p className="hint" style={{ marginBottom: 0 }}>
            提示：在飞牛「应用设置 → 应用权限」勾选新的 NAS 文件夹并授予「读写」权限后，应用会自动同步挂载（如未立即出现，重启一次应用即可在上方选择器中切换）。
          </p>
          {showDirPicker && (
            <DirectoryPicker
              api={api}
              current={task.folder}
              currentRoot={task.archive_root}
              onSelect={(name, rootId) => {
                set({ ...task, folder: name, archive_root: rootId });
              }}
              onClose={() => setShowDirPicker(false)}
            />
          )}
          {directoryConflict && (
            <p role="alert" className="inline-error">
              {result?.occupied || imported?.blank
                ? "该目录已被其他任务使用，请另选目录。"
                : "当前目录属于另一个账号或服务区域，请更换子目录。"}
            </p>
          )}
        </section>

        <section className="step-card">
          <div className="step-head">
            <span className="step-badge">3</span>
            <div>
              <h2>备份范围与运行计划</h2>
              <small>选择要下载的媒体类型以及自动执行频率</small>
            </div>
          </div>

          <div className="scope-cards" role="radiogroup" aria-label="媒体范围">
            <label className={`scope-card ${task.videos === false ? "active" : ""}`}>
              <input
                type="radio"
                name="media_scope"
                checked={task.videos === false}
                onChange={() =>
                  set({ ...task, videos: false, advanced: stripVideoAdvanced(task.advanced) })
                }
              />
              <div>
                <strong>仅静态照片</strong>
                <small>省空间、备份更快（跳过视频与实况动态视频）</small>
              </div>
            </label>
            <label className={`scope-card ${task.videos === true ? "active" : ""}`}>
              <input
                type="radio"
                name="media_scope"
                checked={task.videos === true}
                onChange={() => set({ ...task, videos: true })}
              />
              <div>
                <strong>照片、视频与实况动态</strong>
                <small>完整备份所有原图、视频和 Live Photo 动态部分</small>
              </div>
            </label>
          </div>

          {!imported && s.task && task.videos !== s.task.videos && (
            <p role="status" className="status-note ok">
              {task.videos
                ? "保存后，下次备份将包含视频和实况照片的动态部分。"
                : "保存后，下次备份只下载静态照片，已备份的视频会保留。"}
            </p>
          )}

          <div className="form-grid-2" style={{ marginTop: 12 }}>
            <ScheduleFields rule={schedule} change={change} />
          </div>

          {s.boundedRetryAvailable && (
            <label className="patch-card" style={{ marginTop: 10 }}>
              <input
                type="checkbox"
                checked={task.bounded_retry ?? false}
                onChange={(e) => set({ ...task, bounded_retry: e.target.checked })}
              />
              <div>
                <strong>限制流传输重试次数</strong>
                <small>分别等待 5 秒、15 秒后仍失败则中止并告警。</small>
              </div>
            </label>
          )}
        </section>
      </div>

      <aside className="editor-side">
        <section className="step-card sticky-card">
          <div className="card-head" style={{ marginBottom: 8 }}>
            <h2 style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <Image size={16} /> 生效预览与保存
            </h2>
            {dirPerm && (
              <span className={`pill ${dirPerm.ok ? "ok" : "bad"}`}>
                {dirPerm.ok ? "权限就绪" : "权限异常"}
              </span>
            )}
          </div>
          <small>只校验配置，保存后不会自动启动下载。</small>

          <dl className="storage-location" style={{ marginTop: 12 }}>
            <dt>任务名称</dt>
            <dd>{task.display_name?.trim() || "默认名称"}</dd>
            <dt>目标目录</dt>
            <dd>
              <code>
                {task.folder
                  ? `${((task.archive_root
                      ? s.archiveRoots?.[task.archive_root]?.host_path || s.archiveRoots?.[task.archive_root]?.label
                      : s.archiveRoots?.default?.host_path || archiveLabel(s)?.split("（")[0]) || "PhotoJetty-V1").replace(/\/$/, "")}/${task.folder}`
                  : "尚未设置"}
              </code>
            </dd>
            <dt>媒体范围</dt>
            <dd>{task.videos === null ? "待选择" : task.videos ? "照片、视频与实况" : "仅静态照片"}</dd>
            <dt>运行计划</dt>
            <dd>
              {schedule.mode === "manual"
                ? "仅手动"
                : schedule.mode === "fixed"
                  ? `每天 ${schedule.time}`
                  : `每隔 ${schedule.hours} 小时`}
            </dd>
          </dl>

          {result?.path ? (
            <div style={{ marginBottom: 10 }}>
              <small>文件名示例</small>
              <code>{result.path.split("/").pop()}</code>
            </div>
          ) : problem ? (
            <p className="inline-error">{problem}</p>
          ) : null}

          {result?.advanced_options && result.advanced_options.length > 0 && (
            <details className="preview-options" style={{ marginBottom: 10 }}>
              <summary>已启用的高级参数（{result.advanced_options.length} 项）</summary>
              <code>{result.advanced_options.join(" ")}</code>
            </details>
          )}

          {stale && (
            <div className="version-conflict" style={{ marginBottom: 10 }}>
              <p className="inline-error">配置已被其他窗口修改，请刷新核对。</p>
              <div className="btn-group">
                <button type="button" className="btn-sm" disabled={busy} onClick={() => review(true)}>
                  保留并重新预览
                </button>
                {!imported && (
                  <button type="button" className="light btn-sm" disabled={busy} onClick={() => review(false)}>
                    载入最新
                  </button>
                )}
              </div>
            </div>
          )}

          {replacing && !stale && (
            sourcePending ? (
              <p className="inline-error">原任务计划待核对，仅可另存为新任务。</p>
            ) : (
              <label className="row" style={{ marginBottom: 10, fontSize: 12.5 }}>
                <input
                  type="checkbox"
                  checked={confirmed}
                  onChange={(e) => confirm(e.target.checked)}
                />
                确认替换原任务（不改动已有文件）
              </label>
            )
          )}

          <div className="editor-submit">
            {!(replacing && sourcePending) && (
              <button
                style={{ width: "100%" }}
                disabled={!result?.path || blocked || directoryConflict || result.schedule?.pending}
              >
                {replacing ? "替换并保存" : "保存任务设置"}
                <ArrowRight size={15} />
              </button>
            )}
            {replacing && add && adding && (
              <button
                type="button"
                className="light"
                style={{ width: "100%" }}
                disabled={!result?.path || busy || !!s.active || stale || !!directoryConflict || result?.current_folder || incomplete}
                onClick={() => {
                  if (task.videos !== null && confirmDestructiveSave()) {
                    add({ ...outgoingTask(task), videos: task.videos }, v, schedule);
                  }
                }}
              >
                另存为新任务
              </button>
            )}
            {cancel && (
              <button className="light" type="button" style={{ width: "100%" }} disabled={busy} onClick={cancel}>
                {imported?.blank ? "取消新建" : "取消导入"}
              </button>
            )}
          </div>
          <p className="hint" style={{ marginTop: 10, marginBottom: 0 }}>
            默认按年月分目录并保留原文件名（仅重名且大小不同时加后缀）；核对备份前请保留原件。
          </p>
        </section>
      </aside>
      <AdvancedSettingsPanel
        value={task.advanced}
        videos={task.videos === true}
        jpegPatchAvailable={Boolean(s.jpegPatchAvailable)}
        boundedRetryAvailable={Boolean(s.boundedRetryAvailable)}
        discovery={s.discovery}
        linked={Boolean(s.linked)}
        taskId={s.id ?? "primary"}
        onDiscover={(tid) => api("discover", { task_id: tid })}
        onChange={(next) => set({ ...task, advanced: next })}
      />
    </form>
  );
}
function noticeFragment() {
  const hash = window.location.hash;
  return /^#\/(account|alert)\//.test(hash) ? hash : "";
}

function currentNoticeTarget(state: State, target: { id: string; version: string }, kind: Detail["kind"]) {
  const item = target.id === "primary" ? state : state.others?.[target.id];
  if (!state.login || !item?.task || item.version !== target.version) return false;
  return kind === "expired"
    ? item.reminder === "expired"
    : kind === "renew" && (item.reminder === "renew" || item.reminder === "late");
}

type AccountNotice = { version: string; event: number; expired?: boolean };

function App() {
  const [imported, select] = useState<ImportDraft>();

  const [storageResult, reportStorage] = useState("");
  const [noticeKey, bump] = useState(0);
  const [offline, setOffline] = useState(false);
  const [raw, set] = useState<State>(),
    [page, setPage] = useState(0),
    [err, error] = useState(""),
    [busy, wait] = useState(false);
  const [alertView, setAlertView] = useState<Detail>();
  const [selectedRunLog, setSelectedRunLog] = useState<string>("");
  const [accountEditor, setAccountEditor] = useState<boolean>(false);
  const [settingsTab, setSettingsTab] = useState<"storage" | "smtp" | "notices" | "update">("storage");
  const [logsTab, setLogsTab] = useState<"detail" | "events">("detail");
  const [logRefreshKey, setLogRefreshKey] = useState(0);
  const [logAccountFilter, setLogAccountFilter] = useState<string>("all");
  const [clearingLogs, setClearingLogs] = useState(false);
  const [dismissedRuns, setDismissedRuns] = useState<string[]>(() => {
    try {
      const saved = localStorage.getItem("photojetty.dismissedRuns");
      const parsed = saved ? JSON.parse(saved) : [];
      return Array.isArray(parsed) ? parsed.filter((x): x is string => typeof x === "string") : [];
    } catch {
      return [];
    }
  });
  const [otpCode, setOtpCode] = useState<string>("");
  useEffect(() => {
    setOtpCode("");
  }, [raw?.active?.id, raw?.active?.stage]);
  const [returnNotice, setReturnNotice] = useState<number>();
  function refreshNotices() {
    setReturnNotice(undefined);
    bump((n) => n + 1);
  }
  const [accountNotice, pinAccount] = useState<AccountNotice>();
  function go(index: number, notice?: AccountNotice) {
    pinAccount(notice);
    setReturnNotice(undefined);
    setAlertView(undefined);
    if (index !== 1) {
      setAccountEditor(false);
      choose("primary");
    }
    setPage(index);
  }
  function openAccountSettings(taskId: string) {
    select(undefined);
    choose(taskId);
    setAccountEditor(true);
    setAlertView(undefined);
    pinAccount(undefined);
    error("");
    setPage(1);
    window.scrollTo(0, 0);
  }
  function openAlert(detail: Detail) {
    setReturnNotice(undefined);
    select(undefined);
    choose("primary");
    setAccountEditor(false);
    setAlertView(detail);
    if (detail.action === "storage") {
      setSettingsTab("storage");
    } else {
      setLogAccountFilter("all");
      setSelectedRunLog("");
      if (detail.runId) setLogsTab("detail");
    }
    setPage(detail.action === "storage" ? 3 : 2);
    error("");
    reportStorage("");
    window.scrollTo(0, 0);
  }
  const [readback, setReadback] = useState<
    | { answer: "accepted" | "unknown" | "rejected"; id: string; stage: string }
    | { cancel: "accepted" | "unknown" | "ended"; id: string }
    | { savedId?: string }
    | { launch: "accepted" | "unknown" }
  >();
  const [answerHint, setAnswerHint] = useState("");
  const [readAttempt, retryRead] = useState(0);
  const [selected, choose] = useState("primary");
  const [fragment, setFragment] = useState(noticeFragment);
  const [linkError, setLinkError] = useState("");
  function leaveLink() {
    window.history.replaceState(null, "", window.location.pathname);
    setFragment("");
    setLinkError("");
  }
  useEffect(() => {
    function follow() {
      setLinkError("");
      setFragment(noticeFragment());
    }
    window.addEventListener("hashchange", follow);
    return () => window.removeEventListener("hashchange", follow);
  }, []);
  useEffect(() => {
    if (!fragment || !raw?.login || busy || readback || linkError) return;
    const isAlert = fragment.startsWith("#/alert/");
    const unavailable = isAlert
      ? "此链接没有可用的任务告警。"
      : "此链接没有可用的关联账号。";
    const match = /^#\/(?:account|alert)\/notice\/([1-9]\d*)$/.exec(fragment);
    if (!match || !Number.isSafeInteger(Number(match[1]))) {
      setLinkError(unavailable);
      return;
    }
    let live = true;
    api("notice-detail", { id: Number(match[1]) })
      .then(async (detail: Detail) => {
        if (!live || noticeFragment() !== fragment) return;
        if (isAlert) {
          if (!detail.action) {
            setLinkError(unavailable);
            return;
          }
          openAlert(detail);
          leaveLink();
          return;
        }
        const target = detail.target;
        if (detail.resolved || !target) {
          setLinkError(unavailable);
          return;
        }
        // The notification can arrive between polls, or while a task is being reassigned.
        const latest: State = await api("state");
        if (!live || noticeFragment() !== fragment) return;
        set(latest);
        if (!currentNoticeTarget(latest, target, detail.kind)) {
          setLinkError(unavailable);
          return;
        }
        select(undefined);
        choose(target.id);
        go(1, { version: target.version, event: detail.id });
        setAccountEditor(true);
        error("");
        leaveLink();
        window.scrollTo(0, 0);
      })
      .catch((e) => {
        if (live)
          setLinkError(
            e instanceof RequestRejected || e instanceof NoticeNotFound
              ? unavailable
              : "无法读取通知，请检查连接后重试。",
          );
      });
    return () => {
      live = false;
    };
  }, [fragment, raw?.login, busy, readback, linkError]);
  useEffect(() => reportStorage(""), [page, raw?.login]);
  const other = raw?.others?.[selected];
  const s =
    raw?.login && selected !== "primary"
      ? {
          ...raw,
          ...(other ?? {
            task: null,
            version: "missing",
            repair: true,
            schedule: null,
            linked: false,
            recent: [],
            reminder: null,
          }),
          id: selected,
        }
      : raw;
  useEffect(() => {
    if (!s?.login) {
      select(undefined);
      choose("primary");
      pinAccount(undefined);
    }
  }, [s?.login]);
  useEffect(() => {
    if (busy || (fragment && s?.login && !readback && !s.active)) return;
    let live = true;
    let timer: number;
    async function fetchState() {
      try {
        const data = await api("state");
        if (live && accountNotice && !accountNotice.expired && data.login &&
            !data.active && !readback && !fragment) {
          const detail: Detail = await api("notice-detail", { id: accountNotice.event });
          if (live && !detail.targets?.some((item) => item.id === selected &&
              item.version === accountNotice.version))
            pinAccount({ ...accountNotice, expired: true });
        }
        if (live) {
          setOffline(false);
          set(data);
          if (
            data.active?.id !== s?.active?.id ||
            data.active?.stage !== s?.active?.stage ||
            data.active?.cancelling
          )
            setAnswerHint("");
          if (readback) {
            setReadback(undefined);
            if (!data.login) return;
            if ("answer" in readback) {
              const current = data.active;
              if (
                current?.id === readback.id &&
                !current.cancelling &&
                current.stage === readback.stage
              ) {
                setAnswerHint(
                  readback.answer === "rejected"
                    ? "提交被拒绝，请检查输入后重新提交。"
                    : "当前仍在等待验证信息，请重新输入。",
                );
              } else if (!current && readback.answer === "unknown") {
                error("未收到提交确认，请核对最近运行记录。");
              }
            } else if ("cancel" in readback) {
              const pending =
                data.active?.id === readback.id && data.active.cancelling;
              if (readback.cancel === "ended")
                error("该次运行已结束，未中止。请查看运行记录。");
              else if (!pending)
                error(
                  readback.cancel === "unknown"
                    ? "中止结果未确认。请核对当前运行和最近记录。"
                    : "中止请求已受理，请在运行记录中核对结果。",
                );
            } else if ("launch" in readback) {
              go(0);
              error(
                readback.launch === "unknown"
                  ? "启动结果未确认。请先核对当前运行和最近记录，避免重复启动。"
                  : "",
              );
              window.scrollTo(0, 0);
            } else if (readback.savedId) {
              choose(readback.savedId);
              select(undefined);
              go(0);
              error("");
              window.scrollTo(0, 0);
            } else {
              error(
                "保存结果未确认。已读取最新状态，请核对任务列表后再决定是否保存。",
              );
            }
            return;
          }
          error((previous) =>
            !s || previous === "连接中断，正在重试…" ? "" : previous,
          );
        }
      } catch (e) {
        if (live && accountNotice && e instanceof NoticeNotFound) {
          pinAccount({ ...accountNotice, expired: true });
        } else if (live && gateway && e instanceof RequestRejected) {
          set(undefined);
          error(e.message);
        } else if (live && !readback) {
          setOffline(true);
          error("连接中断，正在重试…");
        }
      } finally {
        if (live) timer = window.setTimeout(fetchState, s?.active ? 650 : 4000);
      }
    }
    fetchState();

    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [s?.active?.id, s?.active?.stage, s?.login, busy, readback, readAttempt, fragment, accountNotice, selected]);
  async function refreshDraft() {
    wait(true);
    error("");
    try {
      const latest: State = await api("state");
      set(latest);
      const item = selected === "primary" ? latest : latest.others?.[selected];
      return !!latest.login && !!item?.task && item.version === s?.version;
    } catch {
      error("无法读取最新配置，请检查连接后重试。");
      return false;
    } finally {
      wait(false);
    }
  }
  async function act(op: string, data = {}, next = 0) {
    wait(true);
    error("");
    setAnswerHint("");
    const launching = op === "start" || op === "manual";
    const saving = taskWrites.includes(op);
    try {
      const scoped = [
        "start",
        "manual",
        "save",
        "task-add",
        "import-save",
      ].includes(op);
      const response = await api(
        op,
        scoped ? { task_id: s?.id, ...data } : data,
      );
      if (op === "answer" && s?.active) {
        setReadback({
          answer: "accepted",
          id: s.active.id,
          stage: s.active.stage,
        });
        return;
      }
      if (op === "cancel" && s?.active) {
        setReadback({ cancel: "accepted", id: s.active.id });
        return;
      }
      if (launching) {
        setReadback({ launch: response?.id ? "accepted" : "unknown" });
        return;
      }
      if (saving) {
        setReadback({ savedId: op === "task-add" ? response.id : selected });
        return;
      }
      if (op === "storage-check") {
        reportStorage(
          response.ok
            ? "本次存储检查通过。"
            : "本次存储检查未通过。",
        );
        refreshNotices();
      }
      set(await api("state"));

      select(undefined);
      if (op !== "storage-check") go(next);
    } catch (e) {
      if (op === "answer" && s?.active) {
        setReadback({
          answer: e instanceof RequestRejected ? "rejected" : "unknown",
          id: s.active.id,
          stage: s.active.stage,
        });
        return;
      }
      if (
        op === "cancel" &&
        s?.active &&
        (e instanceof AlreadyEnded || !(e instanceof RequestRejected))
      ) {
        setReadback({
          cancel: e instanceof AlreadyEnded ? "ended" : "unknown",
          id: s.active.id,
        });
        return;
      }
      if (e instanceof SavedWithoutSchedule) {
        setReadback({ savedId: e.taskId });
        return;
      }
      if (e instanceof DraftConflict) {
        if (!(await refreshDraft())) return;
      } else if ((saving || launching) && !(e instanceof RequestRejected)) {
        setReadback(launching ? { launch: "unknown" } : {});
        return;
      }
      error(e instanceof Error ? e.message : "连接失败");
    } finally {
      wait(false);
    }
  }
  if (!s) return <main>{err || "正在连接…"}</main>;
  const job = s.active;
  const challenge =
    job && !job.cancelling && ["password", "code"].includes(job.stage);
  const appleChallenge = job && (
    <form
      key={job.id + job.stage}
      onSubmit={(e) => {
        e.preventDefault();
        if (job.stage === "code") {
          const val = otpCode.trim();
          if (!/^\d{6}$/.test(val)) return;
          setOtpCode("");
          act("answer", { id: job.id, stage: "code", value: val });
          return;
        }
        const input = e.currentTarget.elements.namedItem("secret") as HTMLInputElement;
        const value = input.value;
        input.value = "";
        act("answer", { id: job.id, stage: job.stage, value });
      }}
    >
      <h2>{job.stage === "code" ? "输入双重认证验证码" : "输入 Apple ID 密码"}</h2>
      <p>{job.account}{job.region ? job.region === "cn" ? " · 中国大陆" : " · 国际区" : ""}</p>
      {job.stage === "code" ? (
        <div className="otp-block">
          <small className="hint" style={{ textAlign: "center", marginBottom: 12 }}>
            请输入信任设备上显示的 6 位验证码（明文显示，支持直接粘贴）
          </small>
          <OtpInput value={otpCode} onChange={setOtpCode} disabled={busy} />
        </div>
      ) : (
        <label>
          Apple 密码
          <input
            disabled={busy}
            name="secret"
            autoComplete="off"
            type="password"
            required
            maxLength={512}
          />
        </label>
      )}
      {(err || answerHint) && <p role="alert" className="inline-error">{err || answerHint}</p>}
      <div className="btn-group" style={{ justifyContent: "center", marginTop: 14 }}>
        <button disabled={busy || (job.stage === "code" && otpCode.length !== 6)}>
          继续验证
        </button>
        <button type="button" className="light" disabled={busy}
          onClick={() => act("cancel", { id: job.id })}>
          中止本次
        </button>
      </div>
    </form>
  );
  if (!s.login && gateway) return <main>请从飞牛重新打开应用。</main>;
  if (!gateway && !s.login)
    return (
      <div className="center">
        {brand}
        {s.initialized ? (
          <form onSubmit={(e) => {
            e.preventDefault();
            const input = e.currentTarget.elements.namedItem("secret") as HTMLInputElement;
            const password = input.value;
            input.value = "";
            act("login", { password });
          }}>
            <h2>管理员登录</h2>
            <p>登录以管理你的照片备份。</p>
            <label>管理密码
              <input disabled={busy} name="secret" autoComplete="current-password"
                type="password" required maxLength={512} />
            </label>
            {err && <p role="alert">{err}</p>}
            <button disabled={busy}>登录</button>
          </form>
        ) : (
          <section>
            <h2>初始化管理员</h2>
            <p>请在部署目录的交互终端执行，完成后页面自动更新。</p>
            <code>docker compose exec app python -m app.admin</code>
          </section>
        )}
      </div>
    );
  if (fragment && !challenge && !readback)
    return (
      <main className="center">
        {brand}
        <section>
          <h2>{fragment.startsWith("#/alert/") ? "任务告警" : "Apple 账号"}</h2>
          {linkError ? (
            <>
              <p role="alert">{linkError}</p>
              <button onClick={() => setLinkError("")}>重新核对</button>
              <button
                className="light"
                onClick={() => {
                  leaveLink();
                  go(3);
                }}
              >
                查看发送记录
              </button>
            </>
          ) : (
            <p role="status">正在核对通知…</p>
          )}
        </section>
      </main>
    );
  const installedVolume = archiveLabel(s);
  const task = s.task;
  const changedTask = !task || s.version !== accountNotice?.version;
  const staleAccount = page === 1 && accountEditor && accountNotice && (changedTask || accountNotice.expired);
  const allTaskEntries = Object.entries({ primary: raw!, ...(raw?.others ?? {}) }).filter(
    ([, item]) => Boolean(item?.task),
  );
  const taskLookup: Record<string, { label: string; email: string }> = {};
  for (const [tid, item] of allTaskEntries) {
    taskLookup[tid] = {
      label: item.taskName || item.taskAlias || item.task!.folder,
      email: item.task!.email,
    };
  }
  const uniqueTargetPaths = Array.from(
    new Set(allTaskEntries.map(([, item]) => taskStorageInfo(s, item.task!).fullPath)),
  );
  const allTargetsOk = allTaskEntries.length
    ? allTaskEntries.every(([, item]) => taskStorageInfo(s, item.task!).ok)
    : s.storage;
  const rootEntries = Object.entries(s.archiveRoots ?? {});
  const needsFolderAuth = Boolean(s.noDefaultShare) && rootEntries.length === 0;
  const headerStorageText = needsFolderAuth
    ? "尚未授权 NAS 目录 · 请先授权"
    : allTaskEntries.length === 1
      ? `${uniqueTargetPaths[0]} · ${allTargetsOk ? "存储就绪" : "目录异常"}`
      : allTaskEntries.length > 1
        ? `${uniqueTargetPaths[0]} 等 ${uniqueTargetPaths.length} 个目录 · ${allTargetsOk ? "全部就绪" : "存在异常"}`
        : `${installedVolume ? installedVolume + " · " : ""}${s.storage ? "存储就绪" : "存储未就绪"}`;

  function dismissRun(rid: string) {
    if (!window.confirm("放弃本次中止状态并将任务恢复为「立即备份」？（运行记录与已下载照片均会保留）")) return;
    setDismissedRuns((prev) => {
      const next = prev.includes(rid) ? prev : [...prev.slice(-49), rid];
      try {
        localStorage.setItem("photojetty.dismissedRuns", JSON.stringify(next));
      } catch {
        // ignore storage errors
      }
      return next;
    });
  }

  const authGuideCard = (
    <section className="card auth-guide-card">
      <div className="card-head">
        <div>
          <h2>首次使用引导：授权 NAS 照片目录</h2>
          <p className="hint" style={{ margin: "4px 0 0" }}>
            飞牛纯原生版不再自动创建多余的默认共享文件夹。请先在应用权限中添加你希望备份到的目录：
          </p>
        </div>
        <button type="button" className="btn-sm" disabled={busy} onClick={() => act("storage-check", {}, 4)}>
          重新检查目录权限
        </button>
      </div>
      <ol className="auth-steps">
        <li>打开飞牛桌面「应用中心」→ 找到「PhotoJetty」→ 点击「应用权限」；</li>
        <li>在「可访问文件夹」中添加一个或多个照片存放目录，并将权限设为「读写」；</li>
        <li>保存后返回此处，点击右上角「重新检查目录权限」即可开始配置账号与任务（无需重启应用）。</li>
      </ol>
    </section>
  );

  const storagePanel = (
    <section className="card">
      <div className="card-head">
        <div>
          <h2>存储检查</h2>
          <p className="hint" style={{ margin: "4px 0 0" }}>
            实时核对所有任务的目标 NAS 目录及已挂载存储根目录的读写权限与剩余空间（要求至少 512 MiB）。
          </p>
        </div>
        <button disabled={busy} onClick={() => act("storage-check", {}, 4)}>
          重新检查
        </button>
      </div>
      {storageResult && <p role="status" className="status-note ok">{storageResult}</p>}

      {needsFolderAuth && (
        <div className="auth-guide" style={{ marginBottom: 14 }}>
          <h3>尚未授权任何 NAS 目录</h3>
          <ol className="auth-steps">
            <li>打开飞牛桌面「应用中心」→ 找到「PhotoJetty」→ 点击「应用权限」；</li>
            <li>在「可访问文件夹」中添加照片存放目录，并将权限设为「读写」；</li>
            <li>保存后点击右上角「重新检查」即可看到已授权目录。</li>
          </ol>
        </div>
      )}

      <h3 style={{ fontSize: 13.5, margin: "14px 0 8px", color: "var(--ink-secondary)" }}>
        任务备份目录状态
      </h3>
      {allTaskEntries.length === 0 ? (
        <p className="empty-note">尚未配置备份任务目录。</p>
      ) : (
        <div className="storage-check-grid">
          {allTaskEntries.map(([tid, item]) => {
            const info = taskStorageInfo(s, item.task!);
            return (
              <div key={tid} className={`storage-check-card ${info.ok ? "ok" : "bad"}`}>
                <div className="storage-check-top">
                  <strong>{item.taskName || item.taskAlias || item.task!.folder}</strong>
                  <span className={`pill ${info.ok ? "ok" : "bad"}`}>
                    {info.ok ? "可读写" : "目录异常"}
                  </span>
                </div>
                <code>{info.fullPath}</code>
                <small>{item.task!.email}</small>
              </div>
            );
          })}
        </div>
      )}

      <h3 style={{ fontSize: 13.5, margin: "16px 0 8px", color: "var(--ink-secondary)" }}>
        已挂载存储根目录
      </h3>
      {rootEntries.length === 0 ? (
        needsFolderAuth ? (
          <p className="empty-note">当前无已授权的存储根目录，请先按上方步骤完成目录授权。</p>
        ) : (
          <StorageLocation state={s} folder={task?.folder} />
        )
      ) : (
        <div className="storage-check-grid">
          {rootEntries.map(([rid, meta]) => {
            const ok = meta.ok !== undefined ? meta.ok : s.storage;
            return (
              <div key={rid} className={`storage-check-card ${ok ? "ok" : "bad"}`}>
                <div className="storage-check-top">
                  <strong>{meta.label}</strong>
                  <span className={`pill ${ok ? "ok" : "bad"}`}>
                    {ok ? "就绪" : "异常"}
                  </span>
                </div>
                <code>{meta.host_path}</code>
                <small>
                  {ok && meta.total_bytes
                    ? `可用 ${fmtGB(meta.free_bytes ?? 0)} / 总计 ${fmtGB(meta.total_bytes)}`
                    : meta.reason || (ok ? "挂载与权限正常" : "无法访问或只读，请检查挂载状态")}
                </small>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
  const runsBase = raw?.history ?? s.history;
  const runs = s.active && !runsBase.some((r) => r.id === s.active!.id)
    ? [s.active, ...runsBase]
    : runsBase;
  const history = (
    <section className="card">
      <div className="card-head">
        <h2>{page === 2 ? "全部运行记录" : "最近运行与异常"}</h2>
        <small>点击任意记录查看完整脱敏明细日志</small>
      </div>
      {!runs.length && <p className="empty-note">还没有运行记录</p>}
      <div className="run-list">
        {runs.slice(0, page === 2 ? 20 : 5).map((r) => {
          const ok = r.stage === "completed";
          const bad = ["failed", "launch_failed", "event_write_failed", "storage_lost", "timeout", "incomplete", "network", "service", "limited"].includes(r.stage);
          const isRunning = r.stage === "running" || (s.active?.id === r.id);
          const tone = isRunning ? "info" : ok ? "ok" : bad ? "bad" : "warn";
          const rTask = r.task_id ? taskLookup[r.task_id] : undefined;
          const acctLabel = rTask
            ? `${rTask.label} · ${rTask.email}`
            : r.account || "";
          return (
            <article
              key={r.id}
              className={`run-row clickable ${selectedRunLog === r.id ? "active" : ""}`}
              onClick={() => {
                setLogAccountFilter("all");
                setSelectedRunLog(r.id);
                if (page !== 2) go(2);
              }}
            >
              <div>
                <div className="run-name">
                  <b>
                    {r.action === "auth"
                      ? "账号验证"
                      : r.action === "backup"
                        ? (r.scheduled ? "计划备份" : "手动备份")
                        : r.action === "dry_run"
                          ? "远程演练"
                          : r.action === "list_names"
                            ? "列出预计下载文件名"
                            : r.action === "xmp_only"
                              ? "仅写入 XMP"
                              : "小批试备份"}
                  </b>
                  <span className={`pill ${tone}`}>
                    {isRunning && s.active?.cancelling
                      ? "正在中止…"
                      : s.writeBlocked && r.stage === "running"
                        ? "结果未写入"
                        : r.needs_review ? "结果待核实" : stages[r.stage] || "未知"}
                  </span>
                </div>
                <small>
                  {acctLabel ? `${acctLabel} · ` : ""}
                  {new Date((r.started || Date.now() / 1000) * 1000).toLocaleString("zh-CN", { hour12: false })} · {r.id.slice(0, 8)}
                </small>
              </div>
              <div className="run-meta">
                {isRunning && s.active && !s.active.cancelling ? (
                  <button
                    type="button"
                    className="btn-danger btn-sm"
                    disabled={busy}
                    onClick={(e) => {
                      e.stopPropagation();
                      act("cancel", { id: s.active!.id });
                    }}
                  >
                    中止备份
                  </button>
                ) : r.files != null && r.files > 0 ? (
                  <small>新增 {r.files} 个文件</small>
                ) : r.action !== "auth" && r.stage !== "running" && r.stage !== "launch_failed" ? (
                  <small>查看明细</small>
                ) : null}
                <ArrowRight size={14} />
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
  const importer = (
    <ImportPreview
      archiveLabel={installedVolume}
      key={selected}
      api={(op, data) => api(op, { ...data, task_id: s.id })}
      edit={(draft) => {
        select(draft);
        setAccountEditor(true);
        go(1);
        error("");
        window.scrollTo(0, 0);
      }}
    />
  );
  const start = (action: string) =>
    act("start", {
      action, version: s.version,
      notice_id: action === "auth" ? accountNotice?.event : undefined,
    });
  const hint =
    s.reminder === "expired"
      ? "会话已失效，需要重新验证。"
      : s.reminder === "renew"
        ? "会话预计约一周后到期（估算），建议重新认证。"
        : s.reminder === "late"
          ? "建议重新认证。"
          : s.reminder === "no_baseline"
            ? "没有可靠的会话起始时间，可主动重新认证。"
            : "";
  const auth = (
    <button
      className={s.linked ? "light" : ""}
      disabled={offline || s.writeBlocked || busy || !!job}
      onClick={() => start("auth")}
    >
      {s.linked || s.reminder === "expired" ? "重新认证" : "验证账号"}
    </button>
  );
  return (
    <>
      {readback && (
        <main className="center">
          {brand}
          <section>
            <h2 role="status">
              {"answer" in readback
                ? {
                    accepted: "已收到验证信息",
                    unknown: "未收到提交确认",
                    rejected: "提交被拒绝",
                  }[readback.answer]
                : "cancel" in readback
                  ? {
                      accepted: "已收到中止请求",
                      unknown: "未收到中止确认",
                      ended: "该次运行已结束",
                    }[readback.cancel]
                  : "launch" in readback
                    ? readback.launch === "accepted"
                      ? "已收到启动确认"
                      : "未收到启动确认"
                    : readback.savedId
                      ? "任务已保存"
                      : "未收到保存确认"}
            </h2>
            <p>
              正在重新读取
              {"answer" in readback ||
              "cancel" in readback ||
              "launch" in readback
                ? "运行状态"
                : "任务列表"}
              ，不会重复提交。
            </p>
            <button className="light" onClick={() => retryRead((n) => n + 1)}>
              重新读取状态
            </button>
          </section>
        </main>
      )}
      <div className="shell" style={readback ? { display: "none" } : undefined}>
        <aside>
          {brand}
          <nav>
            {icons.map((Icon, i) => (
              <button
                key={i}
                className={page === i ? "selected" : ""}
                onClick={() => {
                  if (imported && i === 1) return;
                  select(undefined);
                  go(i);
                  error("");
                }}
              >
                <Icon size={19} />
                {pages[i]}
              </button>
            ))}
          </nav>
          {!gateway && <button onClick={() => act("logout")}>
            <LogOut size={18} />
            退出
          </button>}
        </aside>
        <main>
          <header className="top-header">
            <div>
              <h1>{pages[page]}</h1>
              <div className="status-chips">
                <span
                  className={`chip ${needsFolderAuth ? "warn clickable" : allTargetsOk ? "ok" : "bad"}`}
                  onClick={needsFolderAuth ? () => { setSettingsTab("storage"); go(3); } : undefined}
                >
                  <HardDrive size={13} />
                  {headerStorageText}
                </span>
                <span className={`chip ${s.schedulerEnabled ? "ok" : "muted"}`}>
                  {s.schedulerEnabled ? "自动调度运行中" : "手动调度"}
                </span>
                {s.jpegPatchAvailable && (
                  <span className="chip info">JPEG 扩展名补丁已内置</span>
                )}
              </div>
            </div>
          </header>
          {raw && !staleAccount &&
            page === 1 && accountEditor && !imported &&
            (selected !== "primary" ||
              Object.keys(raw.others ?? {}).length > 0) && (
              <label>
                切换账号 / 任务
                <select
                  disabled={!!job || busy || !!imported}
                  value={selected}
                  onChange={(e) => {
                    pinAccount(undefined);
                    choose(e.target.value);
                    error("");
                  }}
                >
                  {selected !== "primary" && !other && (
                    <option value={selected}>原任务不可用</option>
                  )}
                  {Object.entries({ primary: raw, ...raw.others }).map(
                    ([key, item]) => (
                      <option key={key} value={key}>
                        {item.task
                          ? (item.taskName || item.taskAlias) +
                            " · " +
                            item.task.email +
                            " · " +
                            item.task.folder
                          : "配置需修复"}
                      </option>
                    ),
                  )}
                </select>
              </label>
            )}
          {err && !challenge && <p role="alert">{err}</p>}
          {s.writeBlocked && (
            <p role="alert">
              运行记录无法写入，已暂停新任务。请检查状态卷的剩余空间和写入权限，修复后重启服务。
            </p>
          )}
          {s.repair && (
            <section>
              <h2>当前任务配置不可用</h2>
              <p>
                {s.unsupportedRetry
                  ? "当前引擎不支持有限重试。请将以下文件中的 bounded_retry 改为 false，再重新检查。"
                  : "请检查并修复容器内的配置文件："}
              </p>
              <code>
                {selected === "primary"
                  ? "/state/config.toml"
                  : "/state/task-" + selected + ".toml"}
              </code>
              <button
                type="button"
                className="light"
                disabled={busy}
                onClick={refreshDraft}
              >
                重新读取配置
              </button>
            </section>
          )}
          {job?.stage === "completed" && <section>账号验证已完成</section>}
          {job?.cancelling && page !== 0 && (
            <section role="status">正在中止，等待进程退出…</section>
          )}
          {job &&
            !job.cancelling &&
            !challenge &&
            job.stage !== "completed" &&
            (page !== 0 || job.action === "auth") && (
              <section>
                正在
                {job.action === "auth"
                  ? "验证账号"
                  : job.action === "backup"
                    ? "手动备份"
                    : job.action === "dry_run"
                      ? "远程演练"
                      : job.action === "list_names"
                        ? "列出预计下载文件名"
                        : job.action === "xmp_only"
                          ? "仅写入 XMP"
                          : "小批试备份"}
                …{" "}
                <button
                  className="light"
                  disabled={busy}
                  onClick={() => act("cancel", { id: job.id })}
                >
                  中止本次
                </button>
              </section>
            )}
          {page === 0 && (() => {
            const allEntries = Object.entries({ primary: raw!, ...(raw?.others ?? {}) });
            const configured = allEntries.filter(([, item]) => Boolean(item?.task));
            const linkedCount = configured.filter(([, item]) => item.linked).length;
            const failedRuns = (raw?.history ?? []).filter((r) =>
              ["failed", "launch_failed", "event_write_failed", "storage_lost", "timeout", "incomplete", "network", "service", "limited"].includes(r.stage)
            ).length;
            const reminderRank: Record<string, number> = {
              expired: 4, late: 3, renew: 2, no_baseline: 1, normal: 0,
            };
            const reminderText: Record<string, string> = {
              expired: "需要重新认证",
              late: "建议立即续验",
              renew: "即将到期",
              no_baseline: "待确认有效期",
              normal: "会话正常",
            };
            const worstRem = configured.reduce<string | null>((best, [, item]) => {
              if (!item.linked) return "expired";
              const r = item.reminder ?? "no_baseline";
              if (!best) return r;
              return (reminderRank[r] ?? 0) > (reminderRank[best] ?? 0) ? r : best;
            }, null);
            const latestRun = s.active || raw?.history?.[0];
            const expiryTone = worstRem === "expired" ? "bad" : worstRem === "late" || worstRem === "renew" ? "warn" : worstRem === "normal" ? "ok" : "";
            return (
              <>
                <div className="kpi-grid">
                  <div className="kpi-card clickable" onClick={() => go(1)}>
                    <span className="kpi-label"><UserRound size={14} /> Apple 账号</span>
                    <div className="kpi-value">{linkedCount} / {configured.length}</div>
                    <span className="kpi-sub">已认证 / 已配置任务</span>
                  </div>
                  <div className="kpi-card clickable" onClick={() => go(1)}>
                    <span className="kpi-label"><ShieldCheck size={14} /> 账号有效期</span>
                    <div className={`kpi-value ${expiryTone}`}>
                      {configured.length === 0 ? "尚未添加" : reminderText[worstRem ?? "no_baseline"] ?? "待确认"}
                    </div>
                    <span className="kpi-sub">点击前往账号页续验</span>
                  </div>
                  <div className="kpi-card clickable" onClick={() => go(2)}>
                    <span className="kpi-label"><Clock size={14} /> 最近进度</span>
                    <div className="kpi-value">
                      {s.active ? (stages[s.active.stage] || "进行中") : latestRun ? (stages[latestRun.stage] || "已完成") : "暂无运行"}
                    </div>
                    <span className="kpi-sub">
                      {latestRun
                        ? typeof latestRun.started === "number" && Number.isFinite(latestRun.started)
                          ? `${new Date(latestRun.started * 1000).toLocaleString("zh-CN", { hour12: false })}`
                          : "正在运行…"
                        : "尚未执行备份"}
                    </span>
                  </div>
                  <div className="kpi-card clickable" onClick={() => { setSettingsTab("notices"); go(failedRuns > 0 ? 2 : 3); }}>
                    <span className="kpi-label"><AlertTriangle size={14} /> 失败与通知</span>
                    <div className={`kpi-value ${failedRuns > 0 ? "bad" : "ok"}`}>
                      {failedRuns > 0 ? `${failedRuns} 次异常` : "无异常"}
                    </div>
                    <span className="kpi-sub">
                      {failedRuns > 0 ? "点击查看错误日志" : "查看系统通知与 SMTP"}
                    </span>
                  </div>
                </div>

                {needsFolderAuth && authGuideCard}

                {(() => {
                  const todoItems: { key: string; tone: "warn" | "bad"; text: string; actionLabel: string; onAction: () => void }[] = [];
                  if (needsFolderAuth) {
                    todoItems.push({
                      key: "auth-dir",
                      tone: "warn",
                      text: "尚未授权任何 NAS 照片存放目录",
                      actionLabel: "去授权",
                      onAction: () => { setSettingsTab("storage"); go(3); },
                    });
                  }
                  for (const [id, item] of configured) {
                    const t = item.task!;
                    const title = item.taskName || item.taskAlias || t.folder;
                    if (!item.linked || item.reminder === "expired" || item.reminder === "late" || item.reminder === "renew") {
                      const msg = !item.linked
                        ? "待完成 Apple 账号认证"
                        : item.reminder === "expired"
                          ? "Apple 会话已过期，需重新认证"
                          : item.reminder === "late"
                            ? "会话建议立即续验"
                            : "会话即将到期";
                      todoItems.push({
                        key: `auth-${id}`,
                        tone: !item.linked || item.reminder === "expired" ? "bad" : "warn",
                        text: `${title}：${msg}`,
                        actionLabel: "去认证",
                        onAction: () => { choose(id); go(1); },
                      });
                    }
                    if (!taskStorageInfo(s, t).ok) {
                      todoItems.push({
                        key: `storage-${id}`,
                        tone: "bad",
                        text: `${title}：目标目录权限或挂载异常`,
                        actionLabel: "查存储",
                        onAction: () => { setSettingsTab("storage"); go(3); },
                      });
                    }
                    if (item.repair) {
                      todoItems.push({
                        key: `repair-${id}`,
                        tone: "warn",
                        text: `${title}：配置文件需要检查修复`,
                        actionLabel: "去检查",
                        onAction: () => openAccountSettings(id),
                      });
                    }
                  }
                  const recentFailed = (raw?.history ?? []).slice(0, 3).find((r) =>
                    ["failed", "launch_failed", "event_write_failed", "storage_lost", "timeout", "incomplete", "network", "service", "limited"].includes(r.stage)
                  );
                  if (recentFailed) {
                    todoItems.push({
                      key: `run-${recentFailed.id}`,
                      tone: "bad",
                      text: `最近存在异常运行记录（${stages[recentFailed.stage] || recentFailed.stage}）`,
                      actionLabel: "看日志",
                      onAction: () => {
                        setLogAccountFilter("all");
                        setSelectedRunLog(recentFailed.id);
                        setLogsTab("detail");
                        go(2);
                      },
                    });
                  }
                  if (todoItems.length === 0) return null;
                  return (
                    <section className="card todo-card">
                      <div className="card-head" style={{ marginBottom: 10 }}>
                        <h2>待处理事项（{todoItems.length}）</h2>
                      </div>
                      <div className="todo-list">
                        {todoItems.map((todo) => (
                          <div key={todo.key} className={`todo-item ${todo.tone}`}>
                            <div className="todo-text">
                              <AlertTriangle size={15} />
                              <span>{todo.text}</span>
                            </div>
                            <button type="button" className="btn-ghost btn-sm" onClick={todo.onAction}>
                              {todo.actionLabel}
                            </button>
                          </div>
                        ))}
                      </div>
                    </section>
                  );
                })()}

                {rootEntries.length > 0 && (
                  <section className="card">
                    <div className="card-head" style={{ marginBottom: 10 }}>
                      <h2><HardDrive size={16} style={{ display: "inline", verticalAlign: "-3px", marginRight: 6 }} />存储空间</h2>
                      <button className="btn-ghost btn-sm" onClick={() => { setSettingsTab("storage"); go(3); }}>
                        存储检查 <ArrowRight size={13} />
                      </button>
                    </div>
                    <div className="storage-overview-list">
                      {rootEntries.map(([rootId, meta]) => {
                        const ok = meta.ok !== false && meta.writable !== false;
                        const total = meta.total_bytes ?? 0;
                        const free = meta.free_bytes ?? 0;
                        const used = total > 0 ? Math.max(0, total - free) : 0;
                        const usedPct = total > 0 ? Math.min(100, Math.round((used / total) * 100)) : 0;
                        const lowSpace = ok && total > 0 && (free / total < 0.1 || free < 10 * 1024 * 1024 * 1024);
                        const barTone = !ok ? "bad" : lowSpace ? "warn" : "ok";
                        return (
                          <div key={rootId} className="storage-overview-item">
                            <div className="storage-overview-top">
                              <div>
                                <strong>{meta.label}</strong>
                                <small>{meta.host_path}</small>
                              </div>
                              <span className={`pill ${barTone}`}>
                                {!ok ? "异常" : lowSpace ? "空间偏低" : "可读写"}
                              </span>
                            </div>
                            {total > 0 ? (
                              <>
                                <div className="usage-bar" aria-label={`已用 ${usedPct}%`}>
                                  <div className={`usage-bar-fill ${barTone}`} style={{ width: `${usedPct}%` }} />
                                </div>
                                <div className="storage-overview-meta">
                                  <span>可用 {fmtGB(free)}</span>
                                  <span>总计 {fmtGB(total)}（已用 {usedPct}%）</span>
                                </div>
                              </>
                            ) : (
                              <small className="hint" style={{ margin: "4px 0 0" }}>
                                {meta.reason || "暂无法读取容量信息"}
                              </small>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </section>
                )}

                {configured.length === 0 ? (
                  <section className="card">
                    <div className="card-head">
                      <div>
                        <h2>开始使用 PhotoJetty</h2>
                        <p className="hint">添加你的 Apple 账号，并选择备份到的 NAS 本地目录即可开始。</p>
                      </div>
                      <button onClick={() => openAccountSettings("primary")}>
                        <Plus size={15} /> 添加 Apple 账号
                      </button>
                    </div>
                  </section>
                ) : (
                  <section className="card">
                    <div className="card-head">
                      <h2>账号与任务状态</h2>
                      <button className="btn-ghost btn-sm" onClick={() => go(1)}>
                        管理全部账号 <ArrowRight size={13} />
                      </button>
                    </div>
                    <div className="run-list">
                      {configured.map(([id, item]) => {
                        const t = item.task!;
                        const title = item.taskName || item.taskAlias || t.folder;
                        const last = item.recent?.[0];
                        const taskActive = Boolean(
                          job &&
                            (job.task_id
                              ? job.task_id === id
                              : job.account && job.account === t.email && job.region === t.region),
                        );
                        const resumable = Boolean(
                          !taskActive &&
                            last &&
                            !dismissedRuns.includes(last.id) &&
                            ["cancelled", "interrupted", "incomplete", "timeout"].includes(last.stage),
                        );
                        return (
                          <article key={id} className="run-row">
                            <div>
                              <div className="run-name">
                                <b>{title}</b>
                                <span className={`pill ${item.linked ? "ok" : "warn"}`}>
                                  {item.linked ? (item.reminder === "renew" || item.reminder === "late" ? "建议续验" : "已认证") : "待认证"}
                                </span>
                                {taskActive && job ? (
                                  <span className="pill info">
                                    {job.cancelling
                                      ? "正在中止…"
                                      : job.action === "auth"
                                        ? "验证中"
                                        : job.action === "sample"
                                          ? "试备份中"
                                          : "备份中"}
                                  </span>
                                ) : last ? (
                                  <span className={`pill ${last.stage === "completed" ? "ok" : last.stage === "running" ? "info" : "bad"}`}>
                                    {stages[last.stage] || last.stage}
                                  </span>
                                ) : null}
                              </div>
                              <small>{t.email} · {taskStorageInfo(s, t).fullPath}</small>
                            </div>
                            <div className="btn-group">
                              {!taskStorageInfo(s, t).ok && (
                                <span className="pill bad">目录异常</span>
                              )}
                              {taskActive && job ? (
                                <>
                                  <button
                                    type="button"
                                    className="btn-ghost btn-sm"
                                    onClick={() => {
                                      setLogAccountFilter("all");
                                      setSelectedRunLog(job.id);
                                      go(2);
                                    }}
                                  >
                                    查看日志
                                  </button>
                                  {!job.cancelling && (
                                    <button
                                      type="button"
                                      className="btn-danger btn-sm"
                                      disabled={busy}
                                      onClick={() => act("cancel", { id: job.id })}
                                    >
                                      中止备份
                                    </button>
                                  )}
                                </>
                              ) : (
                                <>
                                  {item.linked && s.manual && (
                                    <button
                                      className="btn-ghost btn-sm"
                                      disabled={s.writeBlocked || item.schedule?.pending || busy || !!job || !taskStorageInfo(s, t).ok}
                                      onClick={() => {
                                        const prompt = resumable
                                          ? `继续备份「${title}」（${t.email}）到 ${t.folder}？（将自动跳过已下载文件，仅补下剩余部分）`
                                          : `立即备份「${title}」（${t.email}）到 ${t.folder}？`;
                                        if (window.confirm(prompt)) {
                                          act("manual", { task_id: id, version: item.version, folder: t.folder });
                                        }
                                      }}
                                    >
                                      {resumable ? "继续备份" : "立即备份"}
                                    </button>
                                  )}
                                  {resumable && last && (
                                    <button
                                      type="button"
                                      className="btn-ghost btn-sm log-clear-btn"
                                      disabled={clearingLogs || busy || !!job}
                                      onClick={() => void dismissRun(last.id)}
                                    >
                                      取消备份
                                    </button>
                                  )}
                                </>
                              )}
                              <button
                                className="icon-btn"
                                title="账号与备份设置"
                                aria-label={`设置 ${title}`}
                                onClick={() => openAccountSettings(id)}
                              >
                                <Settings size={15} />
                              </button>
                            </div>
                          </article>
                        );
                      })}
                    </div>
                  </section>
                )}

                {!s.storage && (
                  <section className="card">
                    <p className="inline-error">存储挂载不可用，请前往系统设置检查。</p>
                    <button onClick={() => { setSettingsTab("storage"); go(3); }}>前往系统设置</button>
                  </section>
                )}
                {history}
              </>
            );
          })()}
          {page === 1 && !staleAccount && (
            <div hidden={s.repair}>
              {!accountEditor && !imported ? (
                <>
                  <section className="card">
                    <div className="card-head">
                      <div>
                        <h2>已添加的 Apple 账号</h2>
                        <p className="hint">每个账号绑定独立任务名称、NAS 本地目录、相册与补丁开关；点击齿轮进入详细设置。</p>
                      </div>
                      <div className="btn-group">
                        <button
                          disabled={!!job || busy}
                          onClick={() => {
                            if (raw?.task) {
                              choose("primary");
                              select({
                                blank: true,
                                version: raw.version,
                                task: { display_name: "", email: "", folder: "", region: "com", videos: false },
                                schedule: { mode: "manual" },
                              });
                              setAccountEditor(true);
                            } else {
                              openAccountSettings("primary");
                            }
                          }}
                        >
                          <Plus size={15} /> 新增 Apple 账号
                        </button>
                      </div>
                    </div>
                    <div className="account-grid">
                      {Object.entries({ primary: raw!, ...(raw?.others ?? {}) })
                        .filter(([, item]) => Boolean(item?.task))
                        .map(([id, item]) => {
                          const t = item.task!;
                          const title = item.taskName || item.taskAlias || t.folder;
                          const last = item.recent?.[0];
                          const resumable = Boolean(
                            last &&
                              !dismissedRuns.includes(last.id) &&
                              ["cancelled", "interrupted", "incomplete", "timeout"].includes(last.stage),
                          );
                          const remMap: Record<string, string> = {
                            expired: "需要重新认证",
                            late: "建议立即续验",
                            renew: "即将到期",
                            no_baseline: "已认证",
                            normal: "会话正常",
                          };
                          return (
                            <div key={id} className="account-card">
                              <div className="account-card-head">
                                <div>
                                  <div className="account-card-title">{title}</div>
                                  <small>{t.email}</small>
                                </div>
                                <button
                                  type="button"
                                  className="icon-btn"
                                  title="账号与备份设置"
                                  aria-label={`设置 ${title}`}
                                  onClick={() => openAccountSettings(id)}
                                >
                                  <Settings size={16} />
                                </button>
                              </div>
                              <dl className="account-card-meta">
                                <dt>状态</dt>
                                <dd>
                                  <span className={`pill ${item.linked ? (item.reminder === "renew" || item.reminder === "late" ? "warn" : "ok") : "warn"}`}>
                                    {item.linked ? (remMap[item.reminder ?? "normal"] || "已认证") : "待认证"}
                                  </span>
                                </dd>
                                <dt>区域</dt>
                                <dd>{t.region === "cn" ? "中国大陆" : "国际区"}</dd>
                                <dt>NAS 目录</dt>
                                <dd>
                                  <code>{taskStorageInfo(s, t).fullPath}</code>
                                  {!taskStorageInfo(s, t).ok && <span className="pill bad" style={{ marginLeft: 6 }}>目录异常</span>}
                                </dd>
                                <dt>媒体范围</dt>
                                <dd>{t.videos ? "照片、视频与实况" : "仅静态照片"}</dd>
                                <dt>最近结果</dt>
                                <dd>{last ? `${stages[last.stage] || last.stage} · ${new Date(last.started * 1000).toLocaleDateString("zh-CN")}` : "尚未运行"}</dd>
                              </dl>
                              <div className="account-card-actions">
                                <button
                                  type="button"
                                  className="btn-ghost btn-sm"
                                  disabled={s.writeBlocked || busy || !!job}
                                  onClick={() => {
                                    choose(id);
                                    act("start", { action: "auth", version: item.version, task_id: id });
                                  }}
                                >
                                  <ShieldCheck size={14} /> {item.linked ? "重新验证" : "验证登录"}
                                </button>
                                {item.linked && (
                                  <button
                                    type="button"
                                    className="btn-ghost btn-sm"
                                    disabled={s.writeBlocked || !taskStorageInfo(s, t).ok || busy || !!job}
                                    onClick={() => {
                                      choose(id);
                                      act("start", { action: "sample", version: item.version, task_id: id });
                                    }}
                                  >
                                    试备份
                                  </button>
                                )}
                                {item.linked && s.manual && (
                                  <button
                                    type="button"
                                    className="btn-sm"
                                    disabled={s.writeBlocked || item.schedule?.pending || busy || !!job || !taskStorageInfo(s, t).ok}
                                    onClick={() => {
                                      const prompt = resumable
                                        ? `继续备份「${title}」（${t.email}）到 ${t.folder}？（将自动跳过已下载文件，仅补下剩余部分）`
                                        : `立即备份「${title}」到 ${t.folder}？`;
                                      if (window.confirm(prompt)) {
                                        act("manual", { task_id: id, version: item.version, folder: t.folder });
                                      }
                                    }}
                                  >
                                    {resumable ? "继续备份" : "立即备份"}
                                  </button>
                                )}
                                {resumable && last && (
                                  <button
                                    type="button"
                                    className="btn-ghost btn-sm log-clear-btn"
                                    disabled={clearingLogs || busy || !!job}
                                    onClick={() => void dismissRun(last.id)}
                                  >
                                    取消备份
                                  </button>
                                )}
                              </div>
                            </div>
                          );
                        })}
                    </div>
                  </section>
                  {importer}
                </>
              ) : (
                <>
                  <button
                    type="button"
                    className="btn-ghost btn-sm"
                    style={{ marginBottom: 14 }}
                    onClick={() => {
                      select(undefined);
                      setAccountEditor(false);
                      error("");
                    }}
                  >
                    <ArrowLeft size={14} /> 返回 Apple 账号列表
                  </button>
                  {imported && (
                    <Draft
                      s={imported.blank ? raw! : s}
                      refresh={refreshDraft}
                      rechecking={!!readback}
                      imported={imported}
                      add={(task, version, schedule) =>
                        act("task-add", { task, version, schedule })
                      }
                      busy={busy}
                      cancel={() => {
                        select(undefined);
                        setAccountEditor(false);
                        error("");
                      }}
                      save={(task, version, schedule) =>
                        imported.blank
                          ? act("task-add", { task, version, schedule })
                          : act("import-save", {
                              task,
                              version,
                              schedule,
                              intent: s.task ? "replace" : "create",
                            })
                      }
                    />
                  )}
                  <div hidden={!!imported} key={selected}>
                    <Draft
                      s={s}
                      refresh={refreshDraft}
                      rechecking={!!readback}
                      busy={busy}
                      save={(task, version, schedule) =>
                        act("save", { task, version, schedule })
                      }
                    />
                    {task && (
                      <section className="card">
                        <div className="card-head">
                          <div>
                            <h2>账号认证与诊断</h2>
                            <small>{s.linked ? "已保存验证会话，运行前将再次检查。" : "验证账号不会启动下载。"}</small>
                          </div>
                          <div className="btn-group">
                            {auth}
                            {s.linked && (
                              <>
                                <button
                                  type="button"
                                  className="light"
                                  disabled={s.writeBlocked || !taskStorageInfo(s, task).ok || busy || !!job}
                                  onClick={() => start("dry_run")}
                                >
                                  远程演练
                                </button>
                                <button
                                  type="button"
                                  className="light"
                                  disabled={s.writeBlocked || !taskStorageInfo(s, task).ok || busy || !!job}
                                  onClick={() => start("list_names")}
                                >
                                  列出预计下载文件名
                                </button>
                                <button
                                  type="button"
                                  className="light"
                                  disabled={s.writeBlocked || !taskStorageInfo(s, task).ok || busy || !!job}
                                  onClick={() => {
                                    if (window.confirm("仅写入 XMP 侧车元数据，不会下载照片或视频。确定运行一次？"))
                                      start("xmp_only");
                                  }}
                                >
                                  仅写入 XMP
                                </button>
                              </>
                            )}
                          </div>
                        </div>
                        {hint && <p className="hint">{hint}</p>}
                      </section>
                    )}
                    {s.schedule && (
                      <section className="card">
                        <PlanSummary plan={s.schedule} />
                        {s.schedule.sync_required && (
                          <button
                            disabled={busy || !!job || s.writeBlocked}
                            onClick={() =>
                              act("schedule-sync", {
                                task_id: selected,
                                version: s.version,
                              })
                            }
                          >
                            重新同步计划
                          </button>
                        )}
                      </section>
                    )}
                  </div>
                </>
              )}
            </div>
          )}
          {staleAccount && (
            <section className="card">
              <p role="alert">{changedTask
                ? "关联任务已变更，请重新打开通知。"
                : "这条通知已失效，请查看最新通知。"}</p>
              <button onClick={() => { setSettingsTab("notices"); go(3); }}>查看发送记录</button>
            </section>
          )}
          {alertView && (
            <section className="alert-context">
              <strong>
                {alertView.source} · {alertView.reason}
              </strong>
              <small>
                告警 #{alertView.id} ·{" "}
                {new Date(alertView.occurred * 1000).toLocaleString()}
                {alertView.resolved && " · 已关闭"}
              </small>
              {alertView.firstTask && (
                <small>首次触发：{alertView.firstTask}</small>
              )}
              {alertView.action === "events" && !alertView.runId && (
                <small>旧告警未记录运行编号，无法确认对应的运行。可按时间和账号筛选。</small>
              )}
              <button
                className="light"
                disabled={busy}
                onClick={() => {
                  setSettingsTab("notices");
                  go(3);
                  setReturnNotice(alertView.id);
                }}
              >
                返回通知详情
              </button>
              {alertView.action === "storage" && alertView.runId && (
                <button
                  className="light"
                  onClick={() => openAlert({ ...alertView, action: "events" })}
                >
                  查看运行记录
                </button>
              )}
            </section>
          )}
          {page === 3 && alertView && storagePanel}
          {page === 2 && (() => {
            const activeRunId = selectedRunLog || alertView?.runId || s.active?.id || s.history[0]?.id || "";
            const runLabel = (action: string, scheduled?: boolean) =>
              action === "auth"
                ? "账号验证"
                : action === "backup"
                  ? scheduled ? "计划备份" : "手动备份"
                  : action === "dry_run"
                    ? "远程演练"
                    : action === "list_names"
                      ? "列出文件名"
                      : action === "xmp_only"
                        ? "仅写 XMP"
                        : "小批试备份";
            async function clearOneRun(rid: string) {
              if (!window.confirm("删除这条运行记录及其明细日志？不会删除已备份照片。")) return;
              setClearingLogs(true);
              try {
                await api("run-logs-clear", { run_id: rid });
                if (selectedRunLog === rid) setSelectedRunLog("");
                set(await api("state"));
                setLogRefreshKey((n) => n + 1);
              } catch {
                error("删除该运行记录失败，请确认任务不在运行中。");
              } finally {
                setClearingLogs(false);
              }
            }
            async function clearAllLogs() {
              if (!window.confirm("清空所有已结束的运行记录、详细日志和失败计数？不会删除已备份照片。")) return;
              setClearingLogs(true);
              try {
                await api("run-logs-clear", {});
                setSelectedRunLog("");
                set(await api("state"));
                setLogRefreshKey((n) => n + 1);
              } catch {
                error("清空日志失败，请确认当前没有正在运行的任务。");
              } finally {
                setClearingLogs(false);
              }
            }
            async function clearAllEvents() {
              if (!window.confirm("清空所有结构化事件及已结束运行记录？不会删除已备份照片。")) return;
              setClearingLogs(true);
              try {
                await api("events-clear", {});
                setSelectedRunLog("");
                set(await api("state"));
                setLogRefreshKey((n) => n + 1);
              } catch {
                error("清空事件失败，请确认当前没有正在运行的任务。");
              } finally {
                setClearingLogs(false);
              }
            }
            return (
              <div className="settings-layout">
                <div className="subnav" role="tablist" aria-label="日志视图切换">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={logsTab === "detail"}
                    className={logsTab === "detail" ? "active" : ""}
                    onClick={() => setLogsTab("detail")}
                  >
                    运行明细日志
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={logsTab === "events"}
                    className={logsTab === "events" ? "active" : ""}
                    onClick={() => setLogsTab("events")}
                  >
                    结构化事件与导出
                  </button>
                </div>

                {logsTab === "detail" ? (() => {
                  const effectiveFilter =
                    logAccountFilter !== "all" && taskLookup[logAccountFilter]
                      ? logAccountFilter
                      : "all";
                  const filteredHistory = effectiveFilter === "all"
                    ? runs
                    : runs.filter((r) => r.task_id === effectiveFilter);
                  const effectiveRunId =
                    filteredHistory.some((r) => r.id === activeRunId)
                      ? activeRunId
                      : filteredHistory[0]?.id || "";
                  return (
                  <div className="logs-master-detail">
                    <div className="logs-rail">
                      <div className="logs-rail-head">
                        <strong>运行记录（{filteredHistory.length}）</strong>
                      </div>
                      <select
                        className="logs-filter-select"
                        aria-label="按账号筛选运行记录"
                        value={effectiveFilter}
                        onChange={(e) => {
                          setLogAccountFilter(e.target.value);
                          setSelectedRunLog("");
                        }}
                      >
                        <option value="all">全部账号（{runs.length}）</option>
                        {Object.entries(taskLookup).map(([tid, info]) => (
                          <option key={tid} value={tid}>
                            {info.label} · {info.email}
                          </option>
                        ))}
                      </select>
                      {filteredHistory.length === 0 ? (
                        <p className="empty-note">暂无运行记录</p>
                      ) : (
                        filteredHistory.slice(0, 50).map((r) => {
                          const ok = r.stage === "completed";
                          const bad = ["failed", "launch_failed", "event_write_failed", "storage_lost", "timeout", "incomplete", "network", "service", "limited"].includes(r.stage);
                          const tone = r.stage === "running" ? "info" : ok ? "ok" : bad ? "bad" : "warn";
                          const rInfo = r.task_id ? taskLookup[r.task_id] : undefined;
                          return (
                            <div
                              key={r.id}
                              className={`logs-rail-item ${effectiveRunId === r.id ? "active" : ""}`}
                              role="button"
                              tabIndex={0}
                              onClick={() => setSelectedRunLog(r.id)}
                              onKeyDown={(e) => {
                                if (e.key === "Enter" || e.key === " ") setSelectedRunLog(r.id);
                              }}
                            >
                              <div className="logs-rail-row">
                                <b>{runLabel(r.action, r.scheduled)}</b>
                                <div className="row" style={{ gap: 4 }}>
                                  <span className={`pill ${tone}`}>{stages[r.stage] || r.stage}</span>
                                  {r.stage !== "running" && (
                                    <button
                                      type="button"
                                      className="rail-delete-btn"
                                      title="删除此条记录"
                                      aria-label={`删除 ${runLabel(r.action, r.scheduled)}`}
                                      disabled={clearingLogs}
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        void clearOneRun(r.id);
                                      }}
                                    >
                                      <Trash2 size={12} />
                                    </button>
                                  )}
                                </div>
                              </div>
                              {rInfo && (
                                <span className="rail-account-badge">
                                  {rInfo.label} · {rInfo.email}
                                </span>
                              )}
                              <small>
                                {new Date(r.started * 1000).toLocaleString("zh-CN", { hour12: false })}
                                {r.summary
                                  ? ` · ${r.summary.scope === "full" ? "全量" : r.summary.scope === "partial" ? "局部" : "未完成"}`
                                  : ""}
                                {r.files != null && r.files > 0 ? ` · ${r.files} 个文件` : ""}
                              </small>
                            </div>
                          );
                        })
                      )}
                    </div>
                    <RunLogsPanel
                      runId={effectiveRunId}
                      active={Boolean(s.active && effectiveRunId === s.active.id)}
                      summary={filteredHistory.find((r) => r.id === effectiveRunId)?.summary ?? null}
                      clearing={clearingLogs}
                      refreshKey={logRefreshKey}
                      onClear={() => void clearAllLogs()}
                    />
                  </div>
                  );
                })() : (
                  <Events
                    key={alertView?.id + ":" + logRefreshKey}
                    initialRun={alertView?.runId}
                    stages={stages}
                    onClearAll={() => void clearAllEvents()}
                    onSelectRun={(id) => {
                      setLogAccountFilter("all");
                      setSelectedRunLog(id);
                      setLogsTab("detail");
                    }}
                    tasks={Object.fromEntries(
                      Object.entries({ primary: raw, ...raw?.others }).flatMap(
                        ([id, item]) =>
                          item?.task
                            ? [[id, (item.taskName || item.task.folder) + " · " + (item.task.region === "cn" ? "中国大陆" : "国际区")]]
                            : [],
                      ),
                    )}
                  />
                )}
              </div>
            );
          })()}
          {page === 3 && (
            <div className="settings-layout">
              <div className="subnav" role="tablist" aria-label="系统设置分类">
                {(
                  [
                    ["storage", "存储与清理"],
                    ["smtp", "邮件通知"],
                    ["notices", "通知记录"],
                    ["update", "版本与更新"],
                  ] as const
                ).map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    role="tab"
                    aria-selected={settingsTab === key}
                    className={settingsTab === key ? "active" : ""}
                    onClick={() => setSettingsTab(key)}
                  >
                    {label}
                  </button>
                ))}
              </div>
              {settingsTab === "storage" && (
                <>
                  {!alertView && storagePanel}
                  <RetentionCard
                    initial={s.retention}
                    api={api}
                    disabled={busy || !!job}
                    onSaved={(saved) => {
                      set((prev: any) => (prev ? { ...prev, retention: saved } : prev));
                      setLogRefreshKey((n) => n + 1);
                      refreshNotices();
                      void api("state").then(set).catch(() => {});
                    }}
                  />
                  <TrialCleanupPanel api={api} disabled={busy || !!job} />
                </>
              )}
              {settingsTab === "smtp" && (
                <Smtp
                  api={api}
                  changed={refreshNotices}
                  transportEnabled={Boolean(s.smtpTransportEnabled)}
                />
              )}
              {settingsTab === "update" && (
                <UpdateCard
                  currentVersion={s.appVersion || "1.1.0"}
                  api={api}
                  nativeHost={Boolean(s.nativeHost)}
                />
              )}
              {settingsTab === "notices" && (
                <Notices
                  openAlert={openAlert}
                  initialId={returnNotice}
                  key={noticeKey + ":" + (returnNotice ?? "list")}
                  api={api}
                  blocked={busy || !!job}
                  onOpenSmtp={() => setSettingsTab("smtp")}
                  taskLabel={(id) =>
                    (id === "primary" ? raw : raw?.others?.[id])?.taskName ||
                    (id === "primary" ? raw : raw?.others?.[id])?.taskAlias
                  }
                  openTarget={async (target, taskLink, active, detail) => {
                    const latest: State = await api("state");
                    if (!active()) return false;
                    set(latest);
                    if (latest.active || !currentNoticeTarget(latest, target, detail.kind))
                      return false;
                    select(undefined);
                    choose(target.id);
                    setAccountEditor(true);
                    error("");
                    go(1, taskLink ? undefined : { version: target.version, event: detail.id });
                    window.scrollTo(0, 0);
                    return true;
                  }}
                />
              )}
            </div>
          )}
        </main>
        {challenge && !readback && (
          <div className="modal" role="dialog">
            {appleChallenge}
          </div>
        )}
      </div>
    </>
  );
}
const root = createRoot(document.getElementById("root")!);
if (gateway)
  gatewaySignal.addEventListener("abort", () => {
    root.render(
      <main role="alert">
        <p>{gatewaySignal.reason}</p>
        {pendingSaves > 0 && (
          <p>保存结果未确认。重新打开后，请先核对已保存的内容，再决定是否重新提交。</p>
        )}
      </main>,
    );
  }, { once: true });
root.render(<App />);
