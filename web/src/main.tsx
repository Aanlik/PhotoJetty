import { useConfirm, ConfirmProvider } from "./ConfirmDialog";
import { gatewaySignal, rejectGatewayAccess } from "./gatewayAccess";
import { NoticeNotFound, RequestRejected } from "./apiErrors";
type NewTaskDraft = {
  blank: true;
  version: string;
  task: Omit<Task, "videos"> & { videos: boolean | null };
  schedule: Rule;
};
import {
  AdvancedSettingsPanel,
  cleanAdvanced,
  destructiveSummary,
  type Advanced,
  type DiscoveryInfo,
} from "./AdvancedSettings";
import { RunLogsPanel, type RunSummary } from "./RunLogsPanel";
import { RetentionCard } from "./RetentionCard";
import { StoreUpdateCard, UpdateCard, type UpdateInfo } from "./UpdateCard";
import { TrialCleanupPanel } from "./TrialCleanupPanel";
import { OtpInput } from "./OtpInput";
import { DirectoryPicker, fmtGB, type ArchivePermission } from "./DirectoryPicker";
import { BrandLogo } from "./BrandLogo";
import { ScheduleFields, PlanSummary, type Rule, type Plan } from "./Schedule";
import { Smtp } from "./Smtp";
import { Notices, type Detail } from "./Notices";
import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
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
  SlidersHorizontal,
  PanelLeftClose,
  PanelLeftOpen,
  Sparkles,
  Download,
  ExternalLink,
  X,
} from "lucide-react";
import "./style.css";

const gateway = import.meta.env.MODE === "gateway";
const pages = ["概览", "Apple 账号", "运行日志", "系统设置", "冲突处理"];
const icons = [LayoutDashboard, UserRound, History, Settings, AlertTriangle];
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
  incomplete: "备份有未完成项",
  pending_verification: "已有资产待核验",
  cleanup_pending: "备份完成 · 清理待核对",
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
type ConflictRow = {can_dismiss?:boolean;id:number; run:string; keep:boolean; decision:"open"|"keep"|"save"|"verify"|"mismatch"|"running"|"retry"|"allow_delete"|"changed"|"saved"|"interrupted"|"verified"; can_save?:boolean; can_verify?:boolean; can_retry?:boolean; can_allow_delete?:boolean; stale_cleanup?:boolean; rule?:string; detail?:string; asset?:string; version?:string; component?:string; copy_path?:string; recovery_paths?:string[]; interrupted_state?:string; path:string; reason:string; expected:number|null; actual:number|null; task_alias?:string; archive_root?:string|null; folder?:string; library?:string|null};
type State = {
  lastVerified?: number | null;
  conflictCount?: number;
  taskConflictCount?: number;
  cleanupRecoveryCount?: number;
  pendingImports?: number;
  conflictHistory?: number;
  queuedVerification?: number;
  id?: string;
  others?: Record<
    string,
    Pick<
      State,
      | "destinationConflict"
      | "quarantineProblem"
      | "lastVerified"
      | "pendingImports"
      | "conflictHistory"
      | "queuedVerification"
      | "conflictCount"
      | "taskConflictCount"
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
      needs_rebind?: boolean;
      free_bytes?: number;
      total_bytes?: number;
      reason?: string | null;
    }
  >;
  retention?: { log_retention_days: number; notice_retention_days: number };
  appVersion?: string;
  nativeHost?: boolean;
  fnosStore?: boolean;
  noDefaultShare?: boolean;
  jpegPatchAvailable?: boolean;
  schedulerEnabled?: boolean;
  destinationConflict?: string;
  quarantineProblem?: string;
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
function canRetry(run: Run | undefined, action: string, dismissed: string[]) {
  return !!run && run.action === action && !dismissed.includes(run.id) &&
    ["cancelled", "interrupted", "incomplete", "timeout"].includes(run.stage);
}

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
  const cleanBase = basePath.replace(/\/$/, "");
  return {
    rootLabel: meta?.label || (archiveLabel(s)?.split("（")[0] || "PhotoJetty-V1"),
    fullPath: t.folder === "." ? cleanBase : `${cleanBase}/${t.folder}`,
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
      <dd>
        {folder === "."
          ? "当前根目录（最小权限）"
          : folder || (state.repair ? "配置不可用" : "尚未设置")}
      </dd>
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
const taskWrites = ["save", "task-add"];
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
  if ([409, 422].includes(res.status) && (taskWrites.includes(op) || ["preview", "start", "manual"].includes(op))) {
    const detail = (await res.clone().json().catch(() => null))?.detail;
    if (typeof detail === "string" && /[\u3400-\u9fff]/.test(detail)) throw new DraftConflict(detail);
    if (res.status === 409 && taskWrites.includes(op))
      throw new DraftConflict("未保存。请核对目录占用、计划状态和当前运行。");
  }
  if (res.status === 409 && op === "task-delete") {
    const detail = (await res.clone().json().catch(() => null))?.detail;
    if (typeof detail === "string") throw new RequestRejected(detail);
  }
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
function defaultNewTask(jpegPatchAvailable?: boolean): NewTaskDraft["task"] {
  return {
    display_name: "",
    email: "",
    folder: "",
    region: "com",
    videos: true,
    advanced: {
      keep_unicode_in_filenames: true,
      live_photo_mov_filename_policy: "original",
      ...(jpegPatchAvailable ? { preserve_original_jpeg_extension: true } : {}),
    },
  };
}

function Draft({
  s,
  refresh,
  rechecking,
  save,
  imported,
  cancel,
  busy,
}: {
  refresh: () => Promise<boolean>;
  rechecking: boolean;
  imported?: NewTaskDraft;
  cancel?: () => void;
  busy?: boolean;
  s: State;
  save: (task: Task, v: string, schedule: Rule) => void;
}) {
  const confirm = useConfirm();
  const [task, set] = useState<NewTaskDraft["task"]>(
    imported?.task || s.task || defaultNewTask(s.jpegPatchAvailable),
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
  const stale = v !== s.version;
  const sourcePending = !!s.schedule?.pending;
  const adding = !!imported?.blank;
  const incomplete = task.videos === null || !task.region || !task.folder;
  const blocked = incomplete || stale || !!busy || !!s.active;
  const [schedule, change] = useState<Rule>(
    imported?.schedule ?? s.schedule?.rule ?? { mode: "manual" },
  );
  const [result, preview] = useState<{
    path: string;
    schedule: Plan;
    directory_conflict: boolean;
    occupied: boolean;
    destinationConflict?: string;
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
  function outgoingTask(raw: NewTaskDraft["task"]) {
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
          .catch((err) => {
            if (ok)
              setProblem(
                err instanceof DraftConflict ? err.message : "请检查邮箱、目录名和计划格式。固定时刻需填写有效时区。",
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
    preview(undefined);
    updateVersion(s.version);
  }
  async function confirmDestructiveSave(): Promise<boolean> {
    const dangerItems = destructiveSummary(task.advanced);
    if (dangerItems.length === 0) return true;
    return confirm(
      `高危参数保存确认：\n\n当前任务启用了以下可能删除/隔离照片的高危选项：\n- ${dangerItems.join("\n- ")}\n\n确定要保存吗？`,
      { action: "保存设置", danger: true },
    );
  }
  return (
    <form
      className="task-editor-layout"
      onSubmit={async (e) => {
        e.preventDefault();
        if (
          !blocked &&
          !directoryConflict &&
          result?.path &&
          !result.schedule?.pending &&
          task.videos !== null &&
          await confirmDestructiveSave()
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
              <h2>{imported?.blank ? "新增 Apple 账号与任务" : "基本信息与 Apple 账号"}</h2>
              <small>给任务起一个清晰的名字，方便管理多个账号或相册</small>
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
                {imported?.blank && (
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
              {!dirPerm.ok && dirPerm.needs_rebind && (
                <button
                  type="button"
                  className="btn-sm"
                  disabled={checkingPerm || busy}
                  onClick={() => {
                    const rid = task.archive_root || "default";
                    setCheckingPerm(true);
                    api("rebind-root", { root_id: rid })
                      .then(async () => {
                        await refresh();
                        await checkLocalPerm(rid);
                      })
                      .catch(() => {
                        setCheckingPerm(false);
                      });
                  }}
                >
                  重新绑定目录
                </button>
              )}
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
                  placeholder="填 . 表示根目录，或选/建子目录"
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
                ? (result?.destinationConflict || "该目录已被其他任务使用，请另选目录。")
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
                {task.bounded_retry && destructiveSummary(task.advanced).length > 0 && (
                  <small style={{ color: "var(--warn)", marginTop: 4, display: "block" }}>
                    提示：当前已开启高危删除选项，引擎在运行时会自动停用有限重试保护，以避免重复执行删除操作。
                  </small>
                )}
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
                  ? (() => {
                      const base = (
                        (task.archive_root
                          ? s.archiveRoots?.[task.archive_root]?.host_path || s.archiveRoots?.[task.archive_root]?.label
                          : s.archiveRoots?.default?.host_path || archiveLabel(s)?.split("（")[0]) || "PhotoJetty-V1"
                      ).replace(/\/$/, "");
                      return task.folder === "." ? base : `${base}/${task.folder}`;
                    })()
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

          <div className="editor-submit">
            <button
              style={{ width: "100%" }}
              disabled={!result?.path || blocked || directoryConflict || result.schedule?.pending}
            >
              {adding ? "创建并保存任务" : "保存任务设置"}
              <ArrowRight size={15} />
            </button>
            {cancel && (
              <button className="light" type="button" style={{ width: "100%" }} disabled={busy} onClick={cancel}>
                取消新建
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

function ConflictList({taskId="",version="",count,latest="",center=false,title="",email="",pendingImports=0,historyCount=0,queuedCount=0,imports=false,history=false,queued=false,recovery=false,onChange}:{taskId?:string;version?:string;count:number;latest?:string;center?:boolean;title?:string;email?:string;pendingImports?:number;historyCount?:number;queuedCount?:number;imports?:boolean;history?:boolean;queued?:boolean;recovery?:boolean;onChange?:()=>void}) {
  const confirm = useConfirm();
  const [open,setOpen]=useState(center||recovery),[pages,setPages]=useState<(number|null)[]>([null]);
  const [rows,setRows]=useState<ConflictRow[]>([]),[more,setMore]=useState(false);
  const [busy,setBusy]=useState(false),[message,setMessage]=useState(""),[refresh,reload]=useState(0);
  const [picked,pick]=useState<number[]>([]);
  const [verifyAll,setVerifyAll]=useState<{count:number;through:number}|null>(null);
  const before=pages[pages.length-1];
  useEffect(()=>{
    if (!open) return;
    let current=true;
    setBusy(true); pick([]); setMessage(""); setRows([]); setMore(false); setVerifyAll(null);
    const request=recovery ? api("cleanup-recovery-list",{before}) :
      api("conflict-list",{task_id:taskId,version,before,...(imports?{imports:true}:history?{history:true}:queued?{queued:true}:center?{exclude_recovery:true}:{})});
    request.then(result=>{
      if(current){setRows(result.rows);setMore(result.more);setVerifyAll(result.verify_all??null);}
    }).catch(()=>{if(current)setMessage("无法读取异常记录，请重新展开后再试。");})
      .finally(()=>{if(current)setBusy(false);});
    return ()=>{current=false;};
  },[taskId,version,open,before,refresh,count,latest,imports,history,queued,recovery,center]);
  async function decide(row:ConflictRow,choice:string){
    if(choice==="allow-delete" && !await confirm(
      `只放行这一个 NAS 文件：\n${row.path}\n\n下次正式备份复核通过后永久删除。不删除 iCloud 文件，也不放行同组实况或 XMP。执行前可撤回。`,
      { action: "放行删除", danger: true }
    )) return;
    if(choice==="verify" && !await confirm("下次备份会读取云端原件并逐字节比对。一致才登记；不会覆盖本地文件。登记后，文件受该任务的清理规则约束。", { action: "下次核验" })) return;
    if(choice==="retry" && !await confirm(`下次备份将重新核对「${row.rule}」：${row.path}。核对通过后会执行该规则，继续吗？`, { action: "重新核对", danger: true })) return;
    if(choice==="acknowledge-recovery" && !await confirm(
      row.recovery_paths?.length
        ? "确认已检查清单、处理需要恢复的文件？此操作仅关闭提示，不会移动或删除文件。"
        : "确认已核对本地文件及隔离目录？此操作仅关闭提示，不会移动或删除文件。",
      { action: "确认已处理" },
    )) return;
    setBusy(true);
    try {
      if(recovery){
        await api("cleanup-recovery-ack",{id:row.id,run:row.run});
        if(rows.length===1 && !more && pages.length>1) setPages(p=>p.slice(0,-1));
      } else await api("conflict-decision",{task_id:taskId,version,id:row.id,run:row.run,choice});
      reload(x=>x+1); onChange?.();
    } catch {setMessage("记录可能已变化，请重新展开并核对。");setBusy(false);}
  }
  const chosen=rows.filter(row=>picked.includes(row.id));
  async function apply(choice:string){
    if(choice==="verify" && !await confirm(`下次备份会逐字节核验选中的 ${chosen.length} 项。一致才登记，不另存或覆盖；登记后适用该任务的清理规则。`, { action: "下次核验" })) return;
    if(choice==="verify-all" && (!verifyAll || !await confirm(`下次备份将读取此任务可批量核验的 ${verifyAll.count} 项云端原件，逐字节比对。实况 MOV 仅忽略容器创建和修改时间；仅时间不同的副本不会获得清理资格。不会覆盖原文件。`, { action: "排队核验" }))) return;
    if(choice==="retry" && !await confirm(`下次备份将重新核对选中的 ${chosen.length} 项，并执行符合条件的删除或隔离规则，继续吗？`, { action: "重新核对", danger: true })) return;
    if(choice==="dismiss" && !await confirm(`隐藏此任务当前的 ${count} 条待核验提示？不会删除照片。文件、云端版本或归属发生变化时会重新提示。`, { action: "隐藏提示" })) return;
    if(choice==="clear" && !await confirm("只清空此任务已结束的冲突日志？待处理项和待执行选择会保留，不删除照片。", { action: "清空冲突日志", danger: true })) return;
    setBusy(true);
    try {
      if(choice==="verify-all") await api("conflict-verify-all",{task_id:taskId,version,...verifyAll});
      else if(choice==="dismiss") await api("dismiss-imports",{task_id:taskId,version,through:rows[0].id,count});
      else if(choice==="clear") await api("conflict-clear",{task_id:taskId,version});
      else await api("conflict-batch",{task_id:taskId,version,choice,items:chosen.map(({id,run,decision})=>({id,run,decision}))});
      if(choice==="clear")setPages([null]);
      reload(x=>x+1); onChange?.();
    } catch {setMessage("操作未完成。请刷新后核对记录。");setBusy(false);}
  }
  const labels:Record<ConflictRow["decision"],string>={open:"待处理",keep:"已保留",save:"待另存",verify:"待核验原件",mismatch:"内容不同",retry:"待复核",allow_delete:"待执行删除",running:"执行中",changed:"条件已变化",saved:"已另存",verified:"已核实",interrupted:"待核查"};
  const reasons=(c:ConflictRow)=>c.reason==="cleanup_recovery"
    ? c.decision==="running" ? "已记录隔离批次，正在清理。" : "清理批次已中断。按清单核对原位置与隔离位置，只恢复仍在隔离中且原位置无同名文件的组件。"
    : c.decision==="changed" ? "旧观察已失效，不代表当前有冲突。" :
    c.decision==="verified" ? "已完成核对。" :
    c.decision==="interrupted" && c.reason==="unverified" ? "核验或另存未完成，原文件已保留。下次备份会重新检查现状。" :
    c.decision==="interrupted" && c.reason==="cleanup" ? (c.interrupted_state==="partial"
      ? "清理执行已中断，部分文件可能已移入隔离目录。请先核对恢复清单与本地文件，确认后再关闭此记录；此操作不会移动或删除文件。"
      : "清理执行意外中断，文件状态不明。请先核对本地文件及 .icloudpd-pruned 隔离目录，确认后再关闭此记录；此操作不会移动或删除文件。") :
    c.decision==="mismatch" ? "本地与 iCloud 原件内容不同，已保留本地文件。" : c.reason==="cleanup" ? `${c.rule}：${c.detail}` :
    c.reason==="size" ? `大小不一致：本地 ${c.actual} 字节，云端 ${c.expected} 字节。` :
    c.reason==="transfer" ? "下载未完成，下次备份会重试。" : c.reason==="xmp" ? "未能生成 XMP。" :
    c.reason==="xmp_preserved" ? "现有 XMP 与本次元数据不同，原文件已保留。" : "无法确认本地文件属于这条云端记录。";
  const selectable=rows.filter(c=>c.reason!=="cleanup_recovery" && c.decision!=="interrupted");
  const body=<>
    {message && <div className="cf-message" role="status">{message} <button onClick={()=>reload(n=>n+1)}>重新读取</button></div>}
    {imports && before===null && rows.length>0 && <button disabled={busy} onClick={()=>apply("dismiss")}>隐藏全部 {count} 条待核验提示</button>}
    {center && verifyAll && <div className="cf-tools">
      <button disabled={busy} onClick={()=>apply("verify-all")}>核验全部 {verifyAll.count} 项</button>
      <span className="cf-count">包含可核验的待处理文件和报「内容不同」的实况 MOV</span>
    </div>}
    {center && queuedCount>0 && <div className="cf-import"><ConflictList queued onChange={onChange} taskId={taskId} version={version} count={queuedCount} latest={latest}/></div>}
    {center && pendingImports>0 && <div className="cf-import"><ConflictList imports onChange={onChange} taskId={taskId} version={version} count={pendingImports} latest={latest}/></div>}
    {busy && !rows.length && <div className="cf-empty">正在读取记录…</div>}
    {!busy && !message && !rows.length && !(center && pendingImports) && <div className="cf-empty"><CheckCircle2 size={20}/>当前没有备份异常记录。</div>}
    {(center || imports) && !!selectable.length && <div className={"cf-tools"+(chosen.length?" has-picks":"")}>
      <button className="cf-select" type="button" disabled={busy} onClick={()=>pick(picked.length===selectable.length?[]:selectable.map(r=>r.id))}>
        <span className={"cf-check"+(chosen.length?" filled":"")} aria-hidden="true">{chosen.length?"✓":""}</span>{picked.length===selectable.length?"取消全选":"全选本页"}</button>
      {!!chosen.length && <><span className="cf-count">已选 {chosen.length} 项</span>
        {chosen.every(c=>c.can_verify) && <button disabled={busy} onClick={()=>apply("verify")}>批量核验并接纳</button>}
        {!imports && chosen.every(c=>c.decision==="open") && <button disabled={busy} onClick={()=>apply("keep")}>批量保留</button>}
        {chosen.every(c=>c.decision==="open"&&c.can_save) && <button disabled={busy} onClick={()=>apply("save")}>批量另存</button>}
        {chosen.every(c=>c.decision==="open"&&c.can_retry) && <button disabled={busy} onClick={()=>apply("retry")}>批量复核清理</button>}
        {chosen.every(c=>["save","keep","retry","verify","allow_delete"].includes(c.decision)) && <button disabled={busy} onClick={()=>apply("open")}>批量撤回</button>}
        {!chosen.every(c=>c.can_verify || c.decision==="open") && !chosen.every(c=>["save","keep","retry","verify","allow_delete"].includes(c.decision)) && <span className="cf-count">请选择相同状态的记录</span>}
      </>}
    </div>}
    {rows.map(c=><div className={"cf-row"+(picked.includes(c.id)?" picked":"")} key={c.id}>
      {(center || imports) && c.reason!=="cleanup_recovery" && c.decision!=="interrupted" && <input type="checkbox" className="cf-box" aria-label={`选择记录 ${c.id}`} checked={picked.includes(c.id)} disabled={busy} onChange={e=>pick(e.target.checked?[...picked,c.id]:picked.filter(i=>i!==c.id))}/>}
      <div className="cf-content">
        <div className="cf-title"><strong>{c.reason==="cleanup_recovery"?"清理批次恢复":c.path.split("/").filter(Boolean).pop()||c.path}</strong><span className={"cf-state state-"+c.decision}>{labels[c.decision]}</span></div>
        {recovery && <p className="cf-reason">原任务：{c.task_alias} · 原备份目录：{c.folder}{c.library && ` · 图库：${c.library}`}</p>}
        <p className="cf-reason">{reasons(c)}</p>
        {c.decision==="allow_delete" && <p className="cf-reason">下次正式备份复核通过后，只删除此文件。</p>}
        {c.stale_cleanup && <p className="cf-reason">这条记录来自旧任务设置，不能批准。请用当前设置运行备份，再处理新的复核记录。</p>}
        {c.recovery_paths?.length ? <div className="cf-info cf-recovery"><strong>恢复清单</strong>
          <ul>{c.recovery_paths.map(path=><li key={path}><code>{path}</code></li>)}</ul>
        </div> : null}
        <details className="cf-info"><summary>查看文件详情</summary><dl><dt>本地路径</dt><dd>{c.path}</dd>
          {recovery && c.archive_root && <><dt>原存储目录 ID</dt><dd>{c.archive_root}</dd></>}
          {c.asset && <><dt>云端记录</dt><dd>{c.asset}{c.version && ` · ${c.version}`}</dd></>}
          {c.component && <><dt>组件</dt><dd>{c.component}</dd></>}{c.copy_path && <><dt>另存位置</dt><dd>{c.copy_path}</dd></>}</dl></details>
        <div className="cf-actions">
          {(c.reason==="cleanup_recovery" || c.reason==="cleanup") && c.decision==="interrupted" && <button disabled={busy} onClick={()=>decide(c,"acknowledge-recovery")}>确认已处理</button>}
          {(imports || c.can_dismiss) && <button disabled={busy} onClick={()=>decide(c,"dismiss")}>保留文件，隐藏提示</button>}
          {!imports && c.decision==="open" && <button disabled={busy} onClick={()=>decide(c,"keep")}>保留，下次复查</button>}
          {c.can_verify && <button disabled={busy} onClick={()=>decide(c,"verify")}>下次核验并接纳</button>}
          {["open","mismatch"].includes(c.decision) && c.can_save && <button disabled={busy} onClick={()=>decide(c,"save")}>保留旧文件，下次另存一份</button>}
          {c.decision==="open" && c.can_retry && <button disabled={busy} onClick={()=>decide(c,"retry")}>下次复核并按规则处理</button>}
          {c.decision==="open" && c.reason==="cleanup" && c.can_allow_delete &&
            <button className="cf-allow-delete" disabled={busy} onClick={()=>decide(c,"allow-delete")}>放行删除</button>}
          {c.decision==="allow_delete" && <button disabled={busy} onClick={()=>decide(c,"open")}>撤回放行</button>}
          {["save","keep","retry","verify"].includes(c.decision) && <button disabled={busy} onClick={()=>decide(c,"open")}>撤回选择</button>}
        </div>
      </div>
    </div>)}
    {center && historyCount>0 && <div className="cf-import"><ConflictList history taskId={taskId} version={version} count={historyCount} latest={latest}/></div>}
    {(pages.length>1||more) && <div className="cf-pages"><span>第 {pages.length} 页</span><div>
      {pages.length>1 && <button disabled={busy} onClick={()=>setPages(p=>p.slice(0,-1))}>上一页</button>}
      {more && <button disabled={busy||!rows.length} onClick={()=>setPages(p=>[...p,rows[rows.length-1].id])}>下一页</button>}</div></div>}
  </>;
  if(recovery) return <section className="cf-panel" aria-label="清理恢复">
    <div className="cf-task"><span className="cf-task-icon"><FolderOpen size={21}/></span>
      <div className="cf-task-name"><h2>清理恢复<span>{count} 项待核查</span></h2><small>更换目录或删除任务后，仍可在这里查看恢复清单。</small></div>
    </div>{body}</section>;
  if(center) return <div className="cf-panel"><div className="cf-task"><span className="cf-task-icon"><FolderOpen size={21}/></span>
    <div className="cf-task-name"><h2>{title}<span>{count} 条活跃异常</span></h2><small>{email}</small></div>
    <button className="cf-clear" disabled={busy||!historyCount} onClick={()=>apply("clear")}><Trash2 size={15}/>清空已结束日志</button></div>{body}</div>;
  return <details className="cf-account" open={open} onToggle={e=>{if(e.target===e.currentTarget)setOpen(e.currentTarget.open)}}>
      <summary>{history?"已结束日志":queued?"已排队，下次备份核验":"已有文件待核验"} · {count} 项</summary>{imports && <p>这些文件已保留，不必逐项处理。同名、同大小不能证明归属；不会据此覆盖或删除。</p>}{body}</details>;

}

function App() {
  const confirm = useConfirm();
  const [imported, select] = useState<NewTaskDraft>();

  const [conflictFilter,setConflictFilter]=useState("");
  const [storageResult, reportStorage] = useState("");
  const [stateRevision,refreshState]=useState(0);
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
  const [logRefreshKey, setLogRefreshKey] = useState(0);
  const [logAccountFilter, setLogAccountFilter] = useState<string>("all");
  const [clearingLogs, setClearingLogs] = useState(false);
  const [sidebarCollapsed, setSidebarCollapsed] = useState<boolean>(() => {
    try {
      return localStorage.getItem("pj_sidebar_collapsed") === "1";
    } catch {
      return false;
    }
  });
  function toggleSidebar() {
    setSidebarCollapsed((prev) => {
      const next = !prev;
      try {
        localStorage.setItem("pj_sidebar_collapsed", next ? "1" : "0");
      } catch {
        // ignore storage errors
      }
      return next;
    });
  }
  const [updateModal, setUpdateModal] = useState<UpdateInfo | null>(null);
  const autoUpdateCheckedRef = useRef(false);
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
    }
    setPage(detail.action === "storage" ? 3 : 2);
    error("");
    reportStorage("");
    window.scrollTo(0, 0);
  }
  const [readback, setReadback] = useState<
    | { answer: "accepted" | "unknown" | "rejected"; id: string; stage: string }
    | { cancel: "accepted" | "unknown" | "ended"; id: string }
    | { savedId?: string; schedulePending?: boolean }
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
  useEffect(() => {
    if (!raw?.login || raw.fnosStore || autoUpdateCheckedRef.current) return;
    autoUpdateCheckedRef.current = true;
    let alive = true;
    api("update-check", {})
      .then((res: UpdateInfo) => {
        if (!alive || !res || res.error || res.has_update !== true || !res.latest_version) {
          return;
        }
        try {
          if (sessionStorage.getItem("pj_dismissed_update") === res.latest_version) {
            return;
          }
        } catch {
          // ignore storage errors
        }
        setUpdateModal(res);
      })
      .catch(() => {
        // Silent on network or API errors; only prompt when a newer version is confirmed.
      });
    return () => {
      alive = false;
    };
  }, [raw?.login, raw?.fnosStore]);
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
              error(
                readback.schedulePending
                  ? "任务配置已保存，但运行计划尚未同步。请前往任务计划点击「重新同步计划」。"
                  : "",
              );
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
  }, [s?.active?.id, s?.active?.stage, s?.login, busy, readback, readAttempt, fragment, accountNotice, selected,stateRevision]);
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
        setReadback({
          savedId: op === "task-add" ? response.id : selected,
        });
        return;
      }
      if (op === "task-delete") {
        choose("primary");
        const state = await api("state");
        set(state);
        select(undefined);
        setAccountEditor(false);
        refreshNotices();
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
      if (op === "rebind-root") {
        reportStorage("目录归属标记已重新绑定，存储已恢复可用。");
        refreshNotices();
      }
      set(await api("state"));

      select(undefined);
      if (op !== "storage-check" && op !== "rebind-root") go(next);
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
        setReadback({ savedId: e.taskId, schedulePending: true });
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
        <button disabled={busy || (job.stage === "code" && !/^\d{6}$/.test(otpCode))}>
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
            <code>docker compose exec photojetty python -m app.admin</code>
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
  const rootEntries = Object.entries(s.archiveRoots ?? {});
  const needsFolderAuth = Boolean(s.noDefaultShare) && rootEntries.length === 0;

  async function dismissRun(rid: string) {
    if (!await confirm("放弃本次中止状态并将任务恢复为「立即备份」？（运行记录与已下载照片均会保留）", { action: "取消备份" })) return;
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
                {!ok && meta.needs_rebind && (
                  <button
                    type="button"
                    className="btn-sm"
                    style={{ marginTop: 8 }}
                    disabled={busy}
                    onClick={() => act("rebind-root", { root_id: rid }, 4)}
                  >
                    重新绑定目录
                  </button>
                )}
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
      <div
        className={`shell ${sidebarCollapsed ? "collapsed" : ""}`}
        style={readback ? { display: "none" } : undefined}
      >
        <aside>
          <div className="sidebar-head">
            <div className="brand-wrap">
              <BrandLogo size={28} />
              <div className="brand-text">
                <strong>PhotoJetty</strong>
                <span>v{s.appVersion || "1.2.0"}</span>
              </div>
            </div>
            <button
              type="button"
              className="sidebar-toggle"
              onClick={toggleSidebar}
              title={sidebarCollapsed ? "展开侧边栏" : "折叠侧边栏"}
              aria-label={sidebarCollapsed ? "展开侧边栏" : "折叠侧边栏"}
            >
              {sidebarCollapsed ? <PanelLeftOpen size={17} /> : <PanelLeftClose size={17} />}
            </button>
          </div>
          <nav aria-label="主导航">
            {[0, 1, 4, 2, 3].map(i => { const Icon = icons[i]; return (
              <button
                key={i}
                title={pages[i]}
                aria-current={page === i ? "page" : undefined}
                className={page === i ? "selected" : ""}
                onClick={() => {
                  if (imported && i === 1) return;
                  select(undefined);
                  go(i);
                  error("");
                }}
              >
                <Icon size={18} />
                <span className="nav-label">{pages[i]}</span>
              </button>
            ); })}
          </nav>
          {!gateway && <button title="退出" onClick={() => act("logout")}>
            <LogOut size={16} />
            <span className="nav-label">退出</span>
          </button>}
        </aside>
        <main>
          <header className="top-header">
            <div className="header-title-row">
              <h1>{pages[page]}</h1>
              <span className={`chip ${s.schedulerEnabled ? "ok" : "muted"}`}>
                <span className={`header-status-dot ${s.schedulerEnabled ? "" : "muted"}`} />
                {s.schedulerEnabled ? "自动调度运行中" : "手动调度"}
              </span>
              {needsFolderAuth && (
                <span
                  className="chip warn clickable"
                  onClick={() => { setSettingsTab("storage"); go(3); }}
                >
                  <HardDrive size={13} />
                  尚未授权目录 · 点击前往
                </span>
              )}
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
            const failedStages = ["failed", "launch_failed", "event_write_failed", "storage_lost", "timeout", "incomplete", "network", "service", "limited"];
            const failedRuns = (raw?.history ?? []).filter((r) => failedStages.includes(r.stage)).length;
            const openAddAccount = () => {
              if (raw?.task) {
                choose("primary");
                select({
                  blank: true,
                  version: raw.version,
                  task: defaultNewTask(s.jpegPatchAvailable),
                  schedule: { mode: "manual" },
                });
                setAccountEditor(true);
                setPage(1);
                window.scrollTo(0, 0);
              } else {
                openAccountSettings("primary");
              }
            };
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
            const recentFailed = (raw?.history ?? []).slice(0, 3).find((r) => failedStages.includes(r.stage));
            if (recentFailed) {
              todoItems.push({
                key: `run-${recentFailed.id}`,
                tone: "bad",
                text: `最近存在异常运行记录（${stages[recentFailed.stage] || recentFailed.stage}）`,
                actionLabel: "看日志",
                onAction: () => {
                  setLogAccountFilter("all");
                  setSelectedRunLog(recentFailed.id);
                  go(2);
                },
              });
            }
            const topTodo = todoItems[0];
            const recentRuns = (raw?.history ?? []).slice(0, 6);
            const runTitle = (action: string, scheduled?: boolean) =>
              action === "auth"
                ? "账号验证"
                : action === "backup"
                  ? (scheduled ? "计划备份" : "手动备份")
                  : action === "list_names"
                    ? "列出文件名"
                    : action === "xmp_only"
                      ? "仅写 XMP"
                      : action === "rebuild_baseline"
                        ? "重建基线"
                        : "试备份";
            const planLabel = (plan?: Plan | null) => {
              const r = plan?.rule;
              if (!r || r.mode === "manual") return "仅手动触发";
              if (r.mode === "fixed") return `每天 ${r.time}（${r.timezone || "Asia/Shanghai"}）`;
              return `每隔 ${r.hours} 小时`;
            };
            return (
              <>
                {topTodo && (
                  <div className={`alert-strip ${topTodo.tone}`} role="status">
                    <div className="alert-strip-text">
                      <AlertTriangle size={15} />
                      <span className="alert-strip-msg">
                        <strong>{todoItems.length} 项待处理：</strong>
                        {topTodo.text}
                        {todoItems.length > 1 ? `（另有 ${todoItems.length - 1} 项）` : ""}
                      </span>
                    </div>
                    <button type="button" className="btn-ghost btn-sm" onClick={topTodo.onAction}>
                      {topTodo.actionLabel}
                    </button>
                  </div>
                )}

                {needsFolderAuth && authGuideCard}

                <section className="card">
                  <div className="card-head">
                    <div>
                      <h2>我的备份任务</h2>
                      <small style={{ marginTop: 2 }}>
                        {configured.length > 0
                          ? "点击「立即备份」即可开始同步，本地已有文件会自动跳过"
                          : "添加 Apple 账号并选择 NAS 目录后即可开始备份"}
                      </small>
                    </div>
                    <button type="button" className="btn-ghost btn-sm" disabled={!!job || busy} onClick={openAddAccount}>
                      <Plus size={14} /> 添加账号
                    </button>
                  </div>

                  {configured.length === 0 ? (
                    <div style={{ padding: "12px 0 4px", display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
                      <p className="hint" style={{ margin: 0 }}>尚未配置任何备份任务。</p>
                      <button type="button" onClick={openAddAccount}>
                        <Plus size={15} /> 添加第一个 Apple 账号
                      </button>
                    </div>
                  ) : (
                    <div className="task-hero-list">
                      {configured.map(([id, item]) => {
                        const t = item.task!;
                        const title = item.taskName || item.taskAlias || t.folder;
                        const last = item.recent?.[0];
                        const storeInfo = taskStorageInfo(s, t);
                        const taskActive = Boolean(
                          job &&
                            (job.task_id
                              ? job.task_id === id
                              : job.account && job.account === t.email && job.region === t.region),
                        );
                        const resumable = !taskActive && canRetry(last, "backup", dismissedRuns);
                        const retrySample = !taskActive && canRetry(last, "sample", dismissedRuns);
                        const authTone = !item.linked
                          ? "warn"
                          : item.reminder === "expired"
                            ? "bad"
                            : item.reminder === "renew" || item.reminder === "late"
                              ? "warn"
                              : "ok";
                        const authText = !item.linked
                          ? "待认证"
                          : item.reminder === "expired"
                            ? "已过期"
                            : item.reminder === "renew" || item.reminder === "late"
                              ? "即将到期"
                              : "已认证";
                        let metaText = "尚未执行过备份";
                        if (taskActive && job) {
                          const elapsed = Math.max(0, Math.round(Date.now() / 1000 - job.started));
                          if (job.cancelling) {
                            metaText = "正在中止，等待进程退出…";
                          } else {
                            metaText = `已启动 ${elapsed < 60 ? `${elapsed} 秒` : `${Math.floor(elapsed / 60)} 分 ${elapsed % 60} 秒`} · 正在同步并跳过已有文件`;
                          }
                        } else if (last?.summary) {
                          const parts =
                            last.action === "rebuild_baseline"
                              ? [`上次重建基线：已绑定 ${last.summary.rebuilt_bound ?? 0} 个文件`]
                              : [
                                  `上次新下载 ${last.summary.downloaded}`,
                                  `跳过 ${last.summary.skipped}`,
                                ];
                          if (last.summary.pending_import) parts.push(`待核验 ${last.summary.pending_import}`);
                          if (last.summary.failed_assets) parts.push(`失败 ${last.summary.failed_assets}`);
                          if (last.summary.duration_sec > 0) {
                            parts.push(
                              last.summary.duration_sec < 60
                                ? `耗时 ${last.summary.duration_sec} 秒`
                                : `耗时 ${Math.floor(last.summary.duration_sec / 60)} 分`,
                            );
                          }
                          metaText = parts.join(" · ");
                        } else if (last) {
                          metaText = `上次运行：${stages[last.stage] || last.stage} · ${new Date(last.started * 1000).toLocaleString("zh-CN", { hour12: false })}`;
                        }
                        return (
                          <div key={id} className="task-hero-row">
                            <div className="task-hero-info">
                              <div className="task-hero-title">
                                <strong>{title}</strong>
                                <span className={`pill ${authTone}`}>{authText}</span>
                                {item.schedule?.manual_paused && item.schedule.rule.mode !== "manual" && (
                                  <span className="pill warn">计划已暂停</span>
                                )}
                                {!storeInfo.ok && <span className="pill bad">目录异常</span>}
                                {taskActive && job ? (
                                  <span className="pill info">
                                    {job.cancelling
                                      ? "正在中止…"
                                      : job.action === "auth"
                                        ? "验证中"
                                        : job.action === "sample"
                                          ? "试备份中"
                                          : "正在备份…"}
                                  </span>
                                ) : resumable ? (
                                  <span className="pill warn">可继续备份</span>
                                ) : last?.stage === "pending_verification" || last?.stage === "cleanup_pending" || last?.stage === "incomplete" ? (
                                  <span className={`pill ${last.stage === "incomplete" ? "bad" : "warn"}`}>{stages[last.stage]}</span>
                                ) : last?.summary ? (
                                  <span className={`pill ${last.summary.scope === "full" || last.summary.scope === "baseline" ? "ok" : last.summary.scope === "partial" ? "warn" : "bad"}`}>
                                    {last.summary.scope_label}
                                  </span>
                                ) : last ? (
                                  <span className={`pill ${last.stage === "completed" ? "ok" : last.stage === "running" ? "info" : "bad"}`}>
                                    {stages[last.stage] || last.stage}
                                  </span>
                                ) : null}
                              </div>
                              <div className="task-hero-sub">{t.email} · {storeInfo.fullPath}</div>
                              <div className="task-hero-plan">
                                <Clock size={12} />
                                {item.schedule?.manual_paused && item.schedule.rule.mode !== "manual" ? (
                                  <span>运行计划：已暂停（原计划：{planLabel(item.schedule)}）</span>
                                ) : (
                                  <>
                                    <span>运行计划：{planLabel(item.schedule)}</span>
                                    {item.schedule?.next && item.schedule.rule.mode !== "manual" && (
                                      <span className="task-hero-next"> · 下次 {item.schedule.next}</span>
                                    )}
                                  </>
                                )}
                              </div>
                              <div className="task-hero-meta">{metaText}</div>
                              {taskActive && job && !job.cancelling && (
                                <div className="task-progress-bar">
                                  <div className="task-progress-bar-fill" />
                                </div>
                              )}
                            </div>
                            <div className="task-hero-actions">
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
                                      中止
                                    </button>
                                  )}
                                </>
                              ) : (
                                <>
                                  {retrySample && item.linked && (
                                    <button type="button" className="btn-sm" disabled={s.writeBlocked || busy || !!job || !storeInfo.ok}
                                      onClick={async () => {
                                        if (await confirm("重新试备份最近 3 项到新的临时目录？", { action: "重新试备份" }))
                                          act("start", { action: "sample", task_id: id, version: item.version });
                                      }}>重新试备份</button>
                                  )}
                                  {item.linked && s.manual ? (
                                    <button
                                      type="button"
                                      disabled={s.writeBlocked || item.schedule?.pending || busy || !!job || !storeInfo.ok}
                                      onClick={async () => {
                                      const prompt = resumable
                                          ? `继续备份「${title}」（${t.email}）到 ${storeInfo.fullPath}？（将自动跳过已下载文件，仅补下剩余部分）`
                                          : `立即备份「${title}」（${t.email}）到 ${storeInfo.fullPath}？`;
                                        if (await confirm(prompt, { action: resumable ? "继续备份" : "立即备份" })) {
                                          act("manual", { task_id: id, version: item.version, folder: t.folder });
                                        }
                                      }}
                                    >
                                      {resumable ? "继续备份" : "立即备份"}
                                    </button>
                                  ) : !item.linked ? (
                                    <button
                                      type="button"
                                      className="btn-ghost btn-sm"
                                      disabled={s.writeBlocked || busy || !!job}
                                      onClick={() => {
                                        choose(id);
                                        act("start", { action: "auth", version: item.version, task_id: id });
                                      }}
                                    >
                                      验证登录
                                    </button>
                                  ) : null}
                                  {resumable && last && (
                                    <button
                                      type="button"
                                      className="btn-ghost btn-sm"
                                      disabled={clearingLogs || busy || !!job}
                                      onClick={() => void dismissRun(last.id)}
                                    >
                                      取消
                                    </button>
                                  )}
                                  {item.schedule && item.schedule.rule.mode !== "manual" && (
                                    <button
                                      type="button"
                                      className="btn-ghost"
                                      disabled={busy || s.writeBlocked}
                                      onClick={() =>
                                        act("schedule-pause", {
                                          task_id: id,
                                          paused: !item.schedule?.manual_paused,
                                        })
                                      }
                                    >
                                      {item.schedule.manual_paused ? "恢复计划" : "暂停计划"}
                                    </button>
                                  )}
                                </>
                              )}
                              <button
                                type="button"
                                className="icon-btn"
                                title="账号与备份设置"
                                aria-label={`设置 ${title}`}
                                onClick={() => openAccountSettings(id)}
                              >
                                <Settings size={15} />
                              </button>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </section>

                <div className="overview-split">
                  <section className="card">
                    <div className="card-head" style={{ marginBottom: 8 }}>
                      <h2>最近运行</h2>
                      <button
                        type="button"
                        className="link-btn"
                        onClick={() => { go(2); }}
                      >
                        查看全部 →
                      </button>
                    </div>
                    {recentRuns.length === 0 ? (
                      <p className="empty-note">暂无运行记录，开始备份后将在此展示。</p>
                    ) : (
                      <div className="recent-compact-list">
                        {recentRuns.map((r) => {
                          const ok = r.stage === "completed";
                          const bad = failedStages.includes(r.stage);
                          const tone = r.stage === "running" ? "info" : ok ? "ok" : bad ? "bad" : "warn";
                          const tInfo = r.task_id ? taskLookup[r.task_id] : undefined;
                          const downloaded = r.summary?.downloaded ?? 0;
                          const deleted = r.summary?.deleted ?? 0;
                          return (
                            <div
                              key={r.id}
                              className="recent-compact-row"
                              role="button"
                              tabIndex={0}
                              onClick={() => {
                                setLogAccountFilter("all");
                                setSelectedRunLog(r.id);
                                go(2);
                              }}
                              onKeyDown={(e) => {
                                if (e.key === "Enter" || e.key === " ") {
                                  setLogAccountFilter("all");
                                  setSelectedRunLog(r.id);
                                  go(2);
                                }
                              }}
                            >
                              <div className="recent-compact-left">
                                <strong>{runTitle(r.action, r.scheduled)}</strong>
                                <span className="recent-compact-task">{tInfo?.label || r.account || ""}</span>
                                {r.stage === "pending_verification" || r.stage === "incomplete" ? (
                                  <span className={`pill ${r.stage === "incomplete" ? "bad" : "warn"}`}>{stages[r.stage]}</span>
                                ) : r.summary && (
                                  <span className={`pill ${r.summary.scope === "full" || r.summary.scope === "baseline" ? "ok" : r.summary.scope === "partial" ? "warn" : "bad"}`}>
                                    {r.summary.scope === "baseline" ? "基线" : r.summary.scope === "full" ? "全量" : r.summary.scope === "partial" ? "局部" : "未完成"}
                                  </span>
                                )}
                              </div>
                              <div className="recent-compact-right">
                                {downloaded > 0 && <span className="recent-delta">+{downloaded}</span>}
                                {deleted > 0 && <span className="recent-delta recent-delta-del">-{deleted}</span>}
                                <span className={`pill ${tone}`}>{stages[r.stage] || r.stage}</span>
                                <span className="recent-time">
                                  {new Date(r.started * 1000).toLocaleString("zh-CN", {
                                    month: "2-digit",
                                    day: "2-digit",
                                    hour: "2-digit",
                                    minute: "2-digit",
                                    hour12: false,
                                  })}
                                </span>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </section>

                  <section className="card">
                    <div className="card-head" style={{ marginBottom: 10 }}>
                      <h2>存储与状态</h2>
                      <button
                        type="button"
                        className="link-btn"
                        onClick={() => { setSettingsTab("storage"); go(3); }}
                      >
                        存储检查 →
                      </button>
                    </div>
                    <div className="storage-compact-list">
                      {rootEntries.length === 0 ? (
                        <p className="empty-note" style={{ padding: "4px 0" }}>
                          {s.storage ? "当前使用默认存储路径。" : "尚未授权可用 NAS 目录，请先完成授权。"}
                        </p>
                      ) : (
                        rootEntries.slice(0, 3).map(([rootId, meta]) => {
                          const ok = meta.ok !== false && meta.writable !== false;
                          const total = meta.total_bytes ?? 0;
                          const free = meta.free_bytes ?? 0;
                          const used = total > 0 ? Math.max(0, total - free) : 0;
                          const usedPct = total > 0 ? Math.min(100, Math.round((used / total) * 100)) : 0;
                          const lowSpace = ok && total > 0 && (free / total < 0.1 || free < 10 * 1024 * 1024 * 1024);
                          const barTone = !ok ? "bad" : lowSpace ? "warn" : "ok";
                          return (
                            <div key={rootId} className="storage-compact-item">
                              <div className="storage-compact-head">
                                <strong title={meta.host_path}>{meta.label}</strong>
                                <span className={`pill ${barTone}`}>
                                  {!ok ? "异常" : lowSpace ? "空间偏低" : "可读写"}
                                </span>
                              </div>
                              {total > 0 ? (
                                <>
                                  <div className="usage-bar">
                                    <div className={`usage-bar-fill ${barTone}`} style={{ width: `${usedPct}%` }} />
                                  </div>
                                  <div className="storage-compact-nums">
                                    <span>可用 {fmtGB(free)}</span>
                                    <span>总计 {fmtGB(total)}</span>
                                  </div>
                                </>
                              ) : (
                                <small>{meta.reason || "暂无法读取容量"}</small>
                              )}
                            </div>
                          );
                        })
                      )}
                    </div>
                    <div className="stat-strip-3">
                      <button type="button" className="stat-tile" onClick={() => go(1)}>
                        <strong>{linkedCount} / {configured.length}</strong>
                        <span>已认证</span>
                      </button>
                      <button type="button" className="stat-tile" onClick={() => go(1)}>
                        <strong className={s.schedulerEnabled ? "tone-ok" : ""}>
                          {s.schedulerEnabled ? "运行中" : "手动"}
                        </strong>
                        <span>自动调度</span>
                      </button>
                      <button
                        type="button"
                        className="stat-tile"
                        onClick={() => {
                          if (failedRuns > 0) {
                            go(2);
                          } else {
                            setSettingsTab("notices");
                            go(3);
                          }
                        }}
                      >
                        <strong className={failedRuns > 0 ? "tone-bad" : "tone-ok"}>{failedRuns}</strong>
                        <span>异常</span>
                      </button>
                    </div>
                  </section>
                </div>

                <div className="overview-footer-strip">
                  <button
                    type="button"
                    className="footer-info-card"
                    onClick={() => { setSettingsTab("smtp"); go(3); }}
                  >
                    <div className="footer-info-top">
                      <span>邮件告警</span>
                      <span className={`pill ${s.smtpTransportEnabled ? "ok" : "muted"}`}>
                        {s.smtpTransportEnabled ? "已启用" : "未启用"}
                      </span>
                    </div>
                    <strong>{s.smtpTransportEnabled ? "SMTP 通道已就绪" : "前往配置 SMTP 告警"}</strong>
                  </button>
                  <button
                    type="button"
                    className="footer-info-card"
                    onClick={() => go(1)}
                  >
                    <div className="footer-info-top">
                      <span>引擎保护能力</span>
                      <span className="pill info">内置补丁</span>
                    </div>
                    <strong>
                      {[
                        s.jpegPatchAvailable ? "JPEG 原始扩展名" : "",
                        s.boundedRetryAvailable ? "有限流传输重试" : "",
                      ].filter(Boolean).join(" · ") || "标准引擎基线"}
                    </strong>
                  </button>
                  <button
                    type="button"
                    className="footer-info-card"
                    onClick={() => { setSettingsTab("update"); go(3); }}
                  >
                    <div className="footer-info-top">
                      <span>应用版本</span>
                      <span className="footer-info-link">检查更新 →</span>
                    </div>
                    <strong>PhotoJetty v{s.appVersion || "1.2.1"}</strong>
                  </button>
                </div>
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
                                task: defaultNewTask(s.jpegPatchAvailable),
                                schedule: { mode: "manual" },
                              });
                              setAccountEditor(true);
                            } else {
                              openAccountSettings("primary");
                            }
                          }}
                        >
                          <Plus size={15} /> 新增任务
                        </button>
                      </div>
                    </div>
                    <div className="account-grid">
                      {Object.entries({ primary: raw!, ...(raw?.others ?? {}) })
                        .filter(([, item]) => Boolean(item?.task))
                        .map(([id, item]) => {
                          const t = item.task!;
                          const title = item.taskName || item.taskAlias || t.folder;
                          const shared = Object.entries({ primary: raw!, ...(raw?.others ?? {}) })
                            .some(([peer, entry]) => peer !== id && entry?.task?.email === t.email
                              && entry.task.region === t.region);
                          const removeLabel = shared ? "删除任务" : "删除账号与任务";
                          const storage = taskStorageInfo(s, t);
                          const last = item.recent?.[0];
                          const resumable = canRetry(last, "backup", dismissedRuns);
                          const retrySample = canRetry(last, "sample", dismissedRuns);
                          const remMap: Record<string, string> = {
                            expired: "需要重新认证",
                            late: "建议立即续验",
                            renew: "即将到期",
                            no_baseline: "已认证",
                            normal: "会话正常",
                          };
                          return (
                            <article key={id} className="account-card">
                              <header className="account-card-head">
                                <span className="account-card-icon" aria-hidden="true"><UserRound size={21} /></span>
                                <div className="account-card-identity">
                                  <h3 className="account-card-title">{title}</h3>
                                  <small>{t.email}</small>
                                  <div className="account-card-status">
                                    <span className={`pill ${!item.linked || ["expired", "renew", "late"].includes(item.reminder ?? "") ? "warn" : "ok"}`}>
                                      {item.linked ? (remMap[item.reminder ?? "normal"] || "已认证") : "待认证"}
                                    </span>
                                    <small>{t.region === "cn" ? "中国大陆" : "国际区"}</small>
                                  </div>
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
                              </header>
                              <dl className="account-card-meta">
                                <div className="account-card-path">
                                  <dt><FolderOpen size={14} aria-hidden="true" /> NAS 目录</dt>
                                  <dd>
                                    <code>{storage.fullPath}</code>
                                    {!storage.ok && <span className="pill bad">目录异常</span>}
                                  </dd>
                                </div>
                                <div>
                                  <dt>最近完整备份</dt>
                                  <dd>{item.lastVerified ? new Date(item.lastVerified * 1000).toLocaleString() : "暂无验证记录"}</dd>
                                </div>
                                <div>
                                  <dt>最近结果</dt>
                                  <dd>{last ? `${stages[last.stage] || last.stage} · ${new Date(last.started * 1000).toLocaleDateString("zh-CN")}` : "尚未运行"}</dd>
                                </div>
                                <div>
                                  <dt>媒体范围</dt>
                                  <dd>{t.videos ? "照片、视频与实况" : "仅静态照片"}</dd>
                                </div>
                              </dl>
                              {destructiveSummary(t.advanced).length > 0 && (
                                <p className="account-card-warning"><AlertTriangle size={15} aria-hidden="true" /> 已启用高危规则 · 冲突文件不会自动处理</p>
                              )}
                              {item.destinationConflict && <p className="inline-error" role="alert">{item.destinationConflict}</p>}
                              {item.quarantineProblem && <p className="inline-error" role="alert">{item.quarantineProblem}</p>}
                              <footer className="account-card-actions">
                                <button
                                  type="button"
                                  className="btn-ghost btn-sm log-clear-btn"
                                  disabled={s.writeBlocked || item.schedule?.pending || busy || !!job}
                                  onClick={async () => {
                                    const consequence = shared
                                      ? "会停止此任务的计划，其他任务和账号登录保持不变。"
                                      : "这是该账号的最后一个任务。删除后会移除此任务和 PhotoJetty 保存的登录会话。";
                                    if (await confirm(`${removeLabel}「${title}」？\n${consequence}\n不会删除 NAS 或 iCloud 中的照片，也不会删除 Apple 账号。`, { action: removeLabel, danger: true })) {
                                      void act("task-delete", { task_id: id, version: item.version, scope: shared ? "task" : "account" }, 1);
                                    }
                                  }}
                                >
                                  <Trash2 size={14} /> {removeLabel}
                                </button>
                                <div className="account-card-backup-actions">
                                  <button
                                    type="button"
                                    className={item.linked ? "btn-ghost btn-sm" : "btn-sm"}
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
                                      title="临时测试下载，会新建 trial- 临时目录，测试后需手动清除"
                                      disabled={s.writeBlocked || !storage.ok || busy || !!job}
                                      onClick={async () => {
                                        if (
                                          await confirm(
                                            "「试备份」是临时测试下载（仅拉取最近 3 项），会在目标 NAS 目录下新建临时目录（trial-xxxx）。\n测试完成后需前往「系统设置 → 存储与清理」手动清除该目录，不会影响正式备份目录。\n\n确定开始试备份吗？",
                                            { action: retrySample ? "重新试备份" : "试备份" },
                                          )
                                        ) {
                                          choose(id);
                                          act("start", { action: "sample", version: item.version, task_id: id });
                                        }
                                      }}
                                    >
                                      {retrySample ? "重新试备份" : "试备份"}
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
                                  {item.linked && s.manual && (
                                    <button
                                      type="button"
                                      className="btn-sm"
                                      disabled={s.writeBlocked || item.schedule?.pending || busy || !!job || !storage.ok}
                                      onClick={async () => {
                                        const prompt = resumable
                                          ? `继续备份「${title}」（${t.email}）到 ${storage.fullPath}？（将自动跳过已下载文件，仅补下剩余部分）`
                                          : `立即备份「${title}」到 ${storage.fullPath}？`;
                                        if (await confirm(prompt, { action: resumable ? "继续备份" : "立即备份" })) {
                                          act("manual", { task_id: id, version: item.version, folder: t.folder });
                                        }
                                      }}
                                    >
                                      {resumable ? "继续备份" : "立即备份"}
                                    </button>
                                  )}
                                </div>
                              </footer>
                            </article>
                          );
                        })}
                    </div>
                  </section>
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
                      s={raw!}
                      refresh={refreshDraft}
                      rechecking={!!readback}
                      imported={imported}
                      busy={busy}
                      cancel={() => {
                        select(undefined);
                        setAccountEditor(false);
                        error("");
                      }}
                      save={(task, version, schedule) =>
                        act("task-add", { task, version, schedule })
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
                                  onClick={() => start("list_names")}
                                >
                                  列出预计下载文件名
                                </button>
                                <button
                                  type="button"
                                  className="light"
                                  disabled={s.writeBlocked || !taskStorageInfo(s, task).ok || busy || !!job}
                                  onClick={async () => {
                                    if (await confirm("仅为已验证的本地副本写入 XMP。无法匹配的旧照片会跳过，不会下载或覆盖照片。确定运行一次？", { action: "写入 XMP" }))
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
                        <PlanSummary plan={s.schedule} enabled={!!s.schedulerEnabled} />
                        {(s.schedule.rule.mode !== "manual" || s.schedule.sync_required) && (
                          <div className="row" style={{ marginTop: 12 }}>
                            {s.schedule.rule.mode !== "manual" && (
                              <button
                                type="button"
                                className="btn-ghost btn-sm"
                                disabled={busy || s.writeBlocked}
                                onClick={() =>
                                  act("schedule-pause", {
                                    task_id: selected,
                                    paused: !s.schedule?.manual_paused,
                                  })
                                }
                              >
                                {s.schedule.manual_paused ? "恢复备份计划" : "暂停备份计划"}
                              </button>
                            )}
                            {s.schedule.sync_required && (
                              <button
                                type="button"
                                className="btn-sm"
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
                          </div>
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
          {page === 4 && (() => {
            const tasks=Object.entries({primary:raw!,...raw?.others}).filter(([,item])=>item.task);
            const shown=tasks.filter(([key])=>!conflictFilter||key===conflictFilter);
            const taskConflicts=(item: (typeof shown)[number][1])=>item.taskConflictCount??item.conflictCount??0;
            const visible=shown.filter(([,item])=>!!conflictFilter||!!taskConflicts(item)||!!item.pendingImports||!!item.conflictHistory||!!item.queuedVerification);
            return <div className="conflict-center">
              <div className="cf-bar"><div><h2>异常记录</h2><p>未处理的文件会保留，其他文件继续备份。</p></div>
                <label className="cf-filter"><SlidersHorizontal size={16}/><select aria-label="按任务筛选" value={conflictFilter} onChange={e=>setConflictFilter(e.target.value)}>
                  <option value="">全部任务</option>{tasks.map(([key,item])=><option key={key} value={key}>{item.taskName||item.taskAlias} · {item.task!.email}</option>)}</select></label></div>
              {!!raw?.cleanupRecoveryCount && <ConflictList recovery count={raw.cleanupRecoveryCount} onChange={()=>refreshState(n=>n+1)}/>}
              {!visible.length && !raw?.cleanupRecoveryCount && <div className="cf-panel cf-empty"><CheckCircle2 size={21}/>当前没有备份异常记录。</div>}
              {visible.map(([key,item])=><ConflictList onChange={()=>refreshState(n=>n+1)} key={key} center taskId={key} title={item.taskName||item.taskAlias||item.task!.folder}
                email={item.task!.email} pendingImports={item.pendingImports} historyCount={item.conflictHistory} queuedCount={item.queuedVerification} count={taskConflicts(item)} version={item.version} latest={item.recent?.[0]?.id+":"+item.recent?.[0]?.stage}/>)}</div>;
          })()}
          {page === 3 && alertView && storagePanel}
          {page === 2 && (() => {
            const activeRunId = selectedRunLog || alertView?.runId || s.active?.id || s.history[0]?.id || "";
            const runLabel = (action: string, scheduled?: boolean) =>
              action === "auth"
                ? "账号验证"
                : action === "backup"
                  ? scheduled ? "计划备份" : "手动备份"
                  : action === "list_names"
                    ? "列出文件名"
                    : action === "xmp_only"
                      ? "仅写 XMP"
                      : action === "rebuild_baseline"
                        ? "重建基线"
                        : "小批试备份";
            async function clearOneRun(rid: string) {
              if (!await confirm("删除这条运行记录及其明细日志？已结束的冲突日志也会清空；待处理决定和照片会保留。", { action: "删除运行记录", danger: true })) return;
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
              if (!await confirm("清空所有已结束的运行记录、详细日志和失败计数？已结束的冲突日志也会清空；待处理决定和照片会保留。", { action: "清空运行记录", danger: true })) return;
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
            return (
              <div className="settings-layout">
                {(() => {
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
                  const selectedRun = filteredHistory.find((r) => r.id === effectiveRunId);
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
                                  ? ` · ${r.summary.scope === "baseline" ? "基线已重建" : r.summary.scope === "full" ? "全量" : r.summary.scope === "partial" ? "局部" : "未完成"}`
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
                      summary={selectedRun?.summary ?? null}
                      onConflicts={() => {
                        const id = selectedRun?.task_id;
                        setConflictFilter(id && taskLookup[id] ? id : "");
                        go(4);
                      }}
                      clearing={clearingLogs}
                      refreshKey={logRefreshKey}
                      onClear={() => void clearAllLogs()}
                    />
                  </div>
                  );
                })()}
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
              {settingsTab === "update" &&
                (s.fnosStore ? (
                  <StoreUpdateCard currentVersion={s.appVersion || "1.1.0"} />
                ) : (
                  <UpdateCard
                    currentVersion={s.appVersion || "1.1.0"}
                    api={api}
                    nativeHost={Boolean(s.nativeHost)}
                  />
                ))}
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
        {updateModal && (
          <div
            className="modal-backdrop"
            role="dialog"
            aria-modal="true"
            aria-labelledby="pj-update-title"
          >
            <div className="update-modal">
              <div className="update-modal-head">
                <div className="update-modal-title">
                  <span className="update-modal-icon">
                    <Sparkles size={18} />
                  </span>
                  <div>
                    <h2 id="pj-update-title">发现新版本 v{updateModal.latest_version}</h2>
                    <small>
                      当前版本 v{updateModal.current_version} → 最新版本 v{updateModal.latest_version}
                    </small>
                  </div>
                </div>
                <button
                  type="button"
                  className="icon-btn"
                  aria-label="关闭更新提示"
                  onClick={() => {
                    try {
                      sessionStorage.setItem("pj_dismissed_update", updateModal.latest_version);
                    } catch {
                      // ignore storage errors
                    }
                    setUpdateModal(null);
                  }}
                >
                  <X size={16} />
                </button>
              </div>
              {updateModal.notes && (
                <pre className="update-modal-notes">{updateModal.notes}</pre>
              )}
              <div className="update-modal-actions">
                <button
                  type="button"
                  className="btn-ghost btn-sm"
                  onClick={() => {
                    try {
                      sessionStorage.setItem("pj_dismissed_update", updateModal.latest_version);
                    } catch {
                      // ignore storage errors
                    }
                    setUpdateModal(null);
                  }}
                >
                  稍后再说
                </button>
                <button
                  type="button"
                  className="btn-ghost btn-sm"
                  onClick={() => {
                    try {
                      sessionStorage.setItem("pj_dismissed_update", updateModal.latest_version);
                    } catch {
                      // ignore storage errors
                    }
                    setUpdateModal(null);
                    setSettingsTab("update");
                    go(3);
                  }}
                >
                  <ExternalLink size={14} /> 查看详情
                </button>
                {updateModal.download_url ? (
                  <a
                    className="btn-link"
                    href={updateModal.download_url}
                    target="_blank"
                    rel="noreferrer"
                    style={{ fontSize: 12.5, padding: "6px 12px" }}
                  >
                    <Download size={14} /> 下载更新包
                  </a>
                ) : (
                  <a
                    className="btn-link"
                    href={updateModal.release_url}
                    target="_blank"
                    rel="noreferrer"
                    style={{ fontSize: 12.5, padding: "6px 12px" }}
                  >
                    <ExternalLink size={14} /> 前往发布页
                  </a>
                )}
              </div>
            </div>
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
root.render(<ConfirmProvider><App /></ConfirmProvider>);
