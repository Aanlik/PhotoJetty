import {
  Archive, ArrowUpRight, CheckCircle2, ChevronDown, ChevronLeft, ChevronRight,
  Cloud, EyeOff, File, FolderOpen, History, ListChecks, LoaderCircle, Shield, X,
  type LucideIcon,
} from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState, type ReactNode, type Ref } from "react";
import { useConfirm } from "./ConfirmDialog";
import { RequestRejected } from "./apiErrors";
import "./conflictWorkspace.css";

type Api = (operation: string, data: object) => Promise<unknown>;
export type CleanupPending = { local: number; cloud: number; isolation: number };
export function cleanupPendingTotal(pending?: CleanupPending) {
  return pending ? pending.local + pending.cloud + pending.isolation : 0;
}
export type ConflictTask = {
  id: string;
  version: string;
  title: string;
  email: string;
  manual?: number;
  imports?: number;
  queued?: number;
  history?: number;
  hidden?: number;
  cleanupPending?: CleanupPending;
  revision?: number;
};
type View = "manual" | "imports" | "queue" | "cleanup" | "hidden" | "history" | "transfers";
type Action = "keep" | "save" | "verify" | "review" | "retry" | "open" | "dismiss" | "restore" | "allow-delete";
type Decision = "open" | "keep" | "save" | "verify" | "mismatch" | "running" | "retry" |
  "allow_delete" | "changed" | "saved" | "interrupted" | "verified";
type Item = { id: number; run: string; decision: Decision; revision?: number };
type Row = Item & {
  path: string;
  reason: string;
  component?: string;
  asset?: string;
  version?: string;
  detail?: string;
  rule?: string;
  can_verify?: boolean;
  can_save?: boolean;
  can_retry?: boolean;
  can_dismiss?: boolean;
  can_allow_delete?: boolean;
  stale_cleanup?: boolean;
  retry_revoked?: boolean;
  actual?: number | null;
  expected?: number | null;
  copy_path?: string;
  task_id?: string;
  task_alias?: string;
  archive_root?: string | null;
  folder?: string;
  library?: string | null;
  recovery_paths?: string[];
  interrupted_state?: string;
  cleanup_outcome?: "local_deleted" | "cloud_deleted" | "isolated";
};
type Counts = Partial<Record<View, number>> & {
  verify_all?: { count: number; through: number; revision: number };
  unfinished_batches?: number;
  batch_tokens?: string[];
  cleanup_pending?: CleanupPending;
};
type Page = { rows: Row[]; total: number; offset: number };
type Review = Record<"local_only" | "single_retry" | "queued" | "stale" | "blocked", number>;
type Skips = { changed: number; unavailable: number };
type Preview = Skips & { eligible: Item[]; review?: Review };
type FilterPreview = Skips & { eligible_count: number; preview?: string; review?: Review };
type Outcome = Skips & { updated: number };
type BatchProgress = Outcome & { processed: number; total: number; done: boolean; next_step: number | null };
type Selection = { items: Item[]; snapshot: string; count: number };
type Feedback = { text: string; tone: "error" | "success" };
type OpenRun = (taskId: string, runId: string) => void;

const pageSizes = [10, 20, 50, 100, 200];
const batchLimit = 80;
const n = new Intl.NumberFormat("zh-CN");
const statuses: Record<Decision, string> = {
  open: "待处理", keep: "已保留", save: "待另存", verify: "待核验", mismatch: "内容不同",
  running: "执行中", retry: "待复核", allow_delete: "待执行删除", changed: "条件已变化",
  saved: "已另存", interrupted: "待核查", verified: "已核验",
};
const reasonLabels: Record<string, string> = {
  size: "大小不一致", unverified: "归属待核验", xmp: "XMP 未生成", xmp_preserved: "XMP 已保留",
  transfer: "下载未完成", cleanup: "清理规则", cleanup_recovery: "清理中断",
};
const filters = [
  ["", "全部类型"], ["size", "大小不一致"], ["unverified", "归属待核验"], ["metadata", "XMP"],
] as const;
const viewLabels: Record<View, string> = {
  manual: "人工待办", imports: "已有文件", queue: "处理队列", cleanup: "清理规则",
  hidden: "已隐藏提示", history: "已结束记录", transfers: "下载未完成记录",
};
const actionLabels: Record<Action, string> = {
  keep: "保留本地", save: "下载并另存", verify: "排队核验", review: "复核所选清理", retry: "重新复核清理",
  open: "撤回选择", dismiss: "隐藏提示", restore: "恢复提示", "allow-delete": "放行删除",
};
const batchActions: Partial<Record<View, Action[]>> = {
  manual: ["keep", "save", "verify"],
  imports: ["verify", "save", "dismiss"],
  queue: ["open"],
  cleanup: ["keep", "review", "open"],
  hidden: ["restore"],
};
const noRows: Record<View, string> = {
  manual: "当前没有需要你决定的文件", imports: "当前没有待核验的已有文件",
  queue: "当前没有排队的文件操作。待执行的清理请到「清理与恢复」查看。",
  cleanup: "当前没有待执行或待复核的清理记录",
  hidden: "当前没有已隐藏的提示", history: "当前没有已结束的记录",
  transfers: "当前没有待重试的下载记录",
};

function entry(row: Row): Item {
  return { id: row.id, run: row.run, decision: row.decision, revision: row.revision };
}
function fileName(row: Row) {
  return row.reason === "cleanup_recovery"
    ? "清理批次恢复"
    : row.path?.split("/").filter(Boolean).at(-1) || row.path || "未记录文件名";
}
const cleanupLabels = { local_deleted: "已删除本地文件", cloud_deleted: "已删除云端原件", isolated: "已隔离文件" };
const cloudRules = new Set(["下载后删除云端原件", "按天数清理云端", "按清单删除"]);
function cloudRecovery(row: Row) {
  return row.reason === "cleanup" && !!row.rule && cloudRules.has(row.rule);
}
function statusLabel(row: Row) {
  if (row.decision !== "verified" || row.reason !== "cleanup") return statuses[row.decision];
  return row.cleanup_outcome ? cleanupLabels[row.cleanup_outcome] : "已结案";
}
function description(row: Row) {
  if (row.reason === "cleanup_recovery") return "清理批次已中断。按恢复清单核对原位置与隔离位置；只恢复原位置没有同名文件的组件。";
  if (row.decision === "interrupted" && cloudRecovery(row)) return "云端删除结果未知。请在 iCloud 照片及「最近删除」核对这个资产，不要仅凭本地文件判断。";
  if (row.decision === "interrupted" && row.reason === "cleanup") return row.interrupted_state === "partial"
    ? "部分文件可能已隔离。请先核对恢复清单与本地文件，再关闭此记录。"
    : "清理已中断，文件状态不明。请核对本地文件及 .icloudpd-pruned 隔离目录。";
  if (row.stale_cleanup) return "旧任务设置的记录不能批准。请先按当前设置运行备份。";
  if (row.retry_revoked) return "旧排队的本地清理已撤销，需按文件重新确认。";
  if (row.decision === "changed") return row.detail || "条件已变化，这条记录已失效。";
  if (row.decision === "verified" && row.reason === "cleanup") return row.cleanup_outcome
    ? cleanupLabels[row.cleanup_outcome] + "。" : "这条旧记录没有留存具体清理结果。";
  if (row.interrupted_state === "copy_occupied") return "另存位置已有文件，未覆盖。请先核对该文件；如需重新另存，将占用文件移到安全位置，再运行备份重新选择。";
  if (row.decision === "verified") return "已完成核验。";
  if (row.decision === "saved") return "云端原件已另存，本地原文件未被覆盖。";
  if (row.decision === "interrupted") return "操作未完成，原文件已保留。下次备份会重新检查。";
  if (row.decision === "mismatch") return "本地与 iCloud 原件内容不同，已保留本地文件。";
  if (row.reason === "cleanup") return [row.rule, row.detail].filter(Boolean).join("：");
  if (row.reason === "size") return `大小不一致：本地 ${row.actual == null ? "—" : n.format(row.actual)} 字节，云端 ${row.expected == null ? "—" : n.format(row.expected)} 字节。`;
  if (row.reason === "transfer") return "下载未完成。下次备份会重试，可到对应的运行日志查看原因。";
  if (row.reason === "xmp") return "未能生成 XMP。";
  if (row.reason === "xmp_preserved") return "现有 XMP 与本次元数据不同，原文件已保留。";
  return "同名、同大小不能证明文件归属。";
}

function actionsFor(row: Row, view: View): Action[] {
  if (view === "hidden") return ["restore"];
  if (view === "transfers" || view === "history") return [];
  const actions: Action[] = [];
  if (row.decision === "open" && (view === "manual" || view === "cleanup")) actions.push("keep");
  if ((view === "manual" || view === "imports" || view === "queue") && row.can_verify) actions.push("verify");
  if ((view === "manual" || view === "imports") && row.can_save && ["open", "mismatch"].includes(row.decision)) actions.push("save");
  if (view === "cleanup" && row.can_retry) actions.push("retry");
  if (view === "cleanup" && row.can_allow_delete) actions.push("allow-delete");
  if ((view === "imports" || view === "queue") && row.can_dismiss) actions.push("dismiss");
  if (["keep", "save", "verify", "retry", "allow_delete"].includes(row.decision)) actions.push("open");
  return actions;
}

function Modal({ title, caption, onClose, children }: {
  title: string; caption: string; onClose: () => void; children: ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);
  return <dialog className="cw-sheet" ref={dialog} aria-labelledby={titleId}
    onCancel={(event) => { event.preventDefault(); onClose(); }}
    onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}>
    <article>
      <div className="cw-sheet-head">
        <div><small>{caption}</small><h2 id={titleId}>文件详情</h2></div>
        <button className="cw-icon-button" type="button" aria-label="关闭文件详情" onClick={onClose}><X size={19} /></button>
      </div>
      <div className="cw-sheet-body">
        <h3>{title}</h3>
        {children}
      </div>
    </article>
  </dialog>;
}

function DetailFields({ row }: { row: Row }) {
  return <>
    <p className="cw-detail-summary">{description(row)}</p>
    <dl className="cw-fields">
      <dt>本地路径</dt><dd>{row.path || "未记录"}</dd>
      {row.task_alias && <><dt>原任务</dt><dd>{row.task_alias}</dd></>}
      {row.folder && <><dt>原备份目录</dt><dd>{row.folder}</dd></>}
      {row.archive_root && <><dt>原存储目录 ID</dt><dd>{row.archive_root}</dd></>}
      {row.library && <><dt>图库</dt><dd>{row.library}</dd></>}
      {row.rule && <><dt>清理规则</dt><dd>{row.rule}</dd></>}
      {row.asset && <><dt>云端记录</dt><dd>{row.asset}</dd></>}
      {row.version && <><dt>云端版本</dt><dd>{row.version}</dd></>}
      {row.component && <><dt>文件组件</dt><dd>{row.component}</dd></>}
      {row.copy_path && <><dt>另存位置</dt><dd>{row.copy_path}</dd></>}
    </dl>
    {!!row.recovery_paths?.length && <div className="cw-manifests"><h4>恢复清单</h4>
      <ul>{row.recovery_paths.map((path) => <li key={path}><code>{path}</code></li>)}</ul>
    </div>}
  </>;
}

function Empty({ children }: { children: ReactNode }) {
  return <div className="cw-empty"><CheckCircle2 size={19} /><span>{children}</span></div>;
}

function Fold({ icon: Icon, title, description, open, onToggle, children, extra, target }: {
  icon: LucideIcon; title: string; description: string; open: boolean; onToggle: () => void;
  children: ReactNode; extra?: ReactNode; target?: Ref<HTMLElement>;
}) {
  const id = useId();
  return <section className="cw-fold" ref={target}>
    <div className="cw-fold-head">
      <button type="button" className="cw-fold-toggle" aria-expanded={open} aria-controls={id} onClick={onToggle}>
        <span className="cw-icon"><Icon size={17} /></span>
        <span className="cw-fold-label"><strong>{title}</strong><small>{description}</small></span>
        <ChevronDown className="cw-chevron" size={17} aria-hidden="true" />
      </button>
      {extra}
    </div>
    <div id={id} hidden={!open} className="cw-fold-body">{children}</div>
  </section>;
}

function RowButton({ row, view, checked, toggle, onClick, disabled }: {
  row: Row; view: View | "recovery"; checked?: boolean; toggle?: (checked: boolean) => void;
  onClick: () => void; disabled: boolean;
}) {
  const status = view === "hidden" ? "已隐藏" : row.decision === "open" && view === "manual"
    ? reasonLabels[row.reason] ?? statuses.open
    : row.decision === "open" && view === "imports" ? "待核验" : statusLabel(row) ?? "待查看";
  return <div className={"cw-row" + (checked ? " is-selected" : "")}>
    {toggle && <input type="checkbox" checked={checked} onChange={(e) => toggle(e.target.checked)}
      aria-label={`选择 ${fileName(row)}`} disabled={disabled} />}
    <span className="cw-icon cw-file-icon"><File size={16} /></span>
    <div className="cw-row-copy">
      <div className="cw-row-title">
        <button className="cw-file-name" type="button" onClick={onClick} disabled={disabled}><span>{fileName(row)}</span></button>
        <span className={`cw-badge cw-state-${row.decision}`}>{status}</span>
      </div>
      <p>{description(row)}</p>
    </div>
    <button className="cw-button cw-row-open" type="button" onClick={onClick} disabled={disabled}>
      {view === "manual" || view === "cleanup" ? "查看并处理" : "查看详情"}<ChevronRight size={14} />
    </button>
  </div>;
}

function actionMessage(choice: Exclude<Action, "review">, eligible: number, row?: Row) {
  const count = n.format(eligible);
  switch (choice) {
    case "keep": return `保留 ${count} 项本地文件，下次备份重新检查现状。`;
    case "verify": return `下次备份核验 ${count} 项：读取云端原件并逐字节对比。一致才登记，不覆盖本地文件；登记后适用当前任务的清理规则。实况 MOV 仅容器时间不同的副本不会获得清理资格。`;
    case "save": return `下次备份复核通过后，将这 ${count} 项 iCloud 原件下载到 NAS，与现有文件放在同一目录，不覆盖现有文件。`;
    case "retry": {
      const effect = row?.rule?.startsWith("隔离") ? "将符合条件的本地文件移入隔离目录" : "删除符合条件的 iCloud 原件";
      return `下次正式备份将重新核对「${row?.rule}」这条记录，复核通过后才会${effect}。\n\n记录：${row?.path}`;
    }
    case "open": return `撤回 ${count} 项尚未执行的选择，不移动或删除文件。`;
    case "dismiss": return `隐藏 ${count} 条提示，不会核验、删除文件或取消已排队的操作。文件、云端版本或归属变化时会重新提示。`;
    case "restore": return `恢复 ${count} 条提示，保留原有的处理状态；不会核验或改变文件。`;
    case "allow-delete": return `只放行这一个 NAS 文件：\n${row?.path ?? ""}\n\n下次正式备份复核通过后永久删除；不删除 iCloud 文件，也不放行同组实况或 XMP。执行前可撤回。`;
  }
}

const reviewLabels: Record<keyof Review, string> = {
  local_only: "需逐文件放行删除",
  single_retry: "可逐项安排清理",
  queued: "已在队列中",
  stale: "任务设置已变化",
  blocked: "当前不能处理",
};

function RecordList({ api, task, view, revision, onChanged, onOpenRun, onLoad }: {
  api: Api; task: ConflictTask; view: View; revision: number; onChanged: () => void; onOpenRun?: OpenRun; onLoad?: () => void;
}) {
  const confirm = useConfirm();
  const [size, setSize] = useState(10);
  const [offset, setOffset] = useState(0);
  const [reason, setReason] = useState("");
  const [page, setPage] = useState<Page>({ rows: [], total: 0, offset: 0 });
  const [picked, setPicked] = useState<Map<number, Item>>(new Map());
  const [selection, setSelection] = useState<Omit<Selection, "items">>();
  const [rowDetail, setRowDetail] = useState<Row>();
  const [loading, setLoading] = useState(true);
  const [acting, setActing] = useState(false);
  const [error, setError] = useState(false);
  const [notice, setNotice] = useState<Feedback>();
  const [review, setReview] = useState<Review>();
  const [readVersion, setReadVersion] = useState(0);
  const selectedAll = useRef<HTMLInputElement>(null);
  const alive = useRef(false);
  const tools = useRef<HTMLDivElement>(null);
  const { id, version, revision: latest } = task;
  const scope = { task_id: id, version, view, reason };
  const selectable = page.rows.filter((row) => batchActions[view] && row.decision !== "running" && row.decision !== "interrupted");
  const markedOnPage = new Set(selectable.filter(row => {
    const item = picked.get(row.id);
    return item?.run === row.run && item.decision === row.decision && item.revision === row.revision;
  }).map(row => row.id));
  const allPage = selectable.length > 0 && markedOnPage.size === selectable.length;
  const busy = acting || loading;
  const selectedCount = selection?.count ?? picked.size;

  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);
  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(false);
    api("conflict-workspace-list", { task_id: id, version, view, reason, offset, limit: size })
      .then((result) => { if (alive) setPage(result as Page); })
      .catch(() => { if (alive) setError(true); })
      .finally(() => { if (alive) { setLoading(false); onLoad?.(); } });
    return () => { alive = false; };
  }, [api, id, version, view, reason, offset, size, latest, revision, readVersion, onLoad]);

  useEffect(() => {
    if (selectedAll.current) selectedAll.current.indeterminate = !allPage && markedOnPage.size > 0;
  }, [allPage, markedOnPage.size]);

  function clearFeedback() {
    setNotice(undefined);
    setReview(undefined);
  }

  function clearPicks() {
    setPicked(new Map());
    setSelection(undefined);
  }

  function updatePicks(rows: Row[], checked: boolean) {
    clearFeedback();
    setSelection(undefined);
    setPicked((current) => {
      const next = new Map(current);
      rows.forEach((row) => checked ? next.set(row.id, entry(row)) : next.delete(row.id));
      return next;
    });
  }

  async function selectFilter() {
    setActing(true);
    clearFeedback();
    try {
      const { items, snapshot, count } = await api("conflict-workspace-selection", { ...scope, snapshot: true }) as Selection;
      setPicked(new Map(items.map((i) => [i.id, i])));
      setSelection({ snapshot, count });
    } catch {
      setNotice({ text: "无法选择筛选结果，请刷新后重试。", tone: "error" });
    } finally { setActing(false); }
  }

  async function act(choice: Action, row?: Row) {
    const snapshot = row ? undefined : selection?.snapshot;
    const items = row ? [entry(row)] : snapshot ? [] : [...picked.values()];
    const total = row ? 1 : selectedCount;
    if (!total) return;
    setActing(true);
    clearFeedback();
    let applied = 0;
    let confirmed = false;
    try {
      const eligible: Item[] = [];
      const info: FilterPreview = { eligible_count: 0, changed: 0, unavailable: 0 };
      const request = { ...scope, choice };
      if (snapshot) {
        setNotice({ text: `正在检查 ${n.format(total)} 项…`, tone: "success" });
        Object.assign(info, await api("conflict-workspace-preview", { ...request, snapshot }) as FilterPreview);
      } else {
        for (let index = 0; index < items.length; index += batchLimit) {
          if (!alive.current) return;
          if (!row) setNotice({ text: `正在检查 ${n.format(Math.min(index + batchLimit, total))} / ${n.format(total)} 项…`, tone: "success" });
          const chunk = await api("conflict-workspace-preview", { ...request, items: items.slice(index, index + batchLimit) }) as Preview;
          eligible.push(...chunk.eligible);
          info.changed += chunk.changed;
          info.unavailable += chunk.unavailable;
          if (chunk.review) {
            info.review ??= { local_only: 0, single_retry: 0, queued: 0, stale: 0, blocked: 0 };
            for (const key of Object.keys(reviewLabels) as (keyof Review)[]) info.review[key] += chunk.review[key];
          }
        }
        info.eligible_count = eligible.length;
      }
      if (!alive.current) return;
      if (choice === "review") {
        setReview(info.review);
        const skipped = info.changed + info.unavailable;
        setNotice({
          text: `已复核 ${n.format(info.eligible_count)} 项${skipped ? `，跳过 ${n.format(skipped)} 项` : ""}。未排队，也未删除文件。`,
          tone: "success",
        });
        return;
      }
      if (!info.eligible_count) {
        setNotice({ text: `没有符合条件的记录（${n.format(info.unavailable)} 项不适用，${n.format(info.changed)} 项已变化）。`, tone: "error" });
        return;
      }
      if (snapshot && !info.preview) throw new Error("Missing batch preview");
      const preSkipped = info.changed + info.unavailable;
      let skipped = preSkipped;
      const message = actionMessage(choice, info.eligible_count, row)
        + (skipped ? `\n\n选中 ${n.format(total)} 项，将跳过 ${n.format(skipped)} 项（${n.format(info.unavailable)} 项不适用，${n.format(info.changed)} 项已变化）。` : "");
      setNotice(undefined);
      const accepted = await confirm(message, { action: actionLabels[choice], danger: choice === "retry" || choice === "allow-delete" });
      if (!accepted || !alive.current) return;
      confirmed = true;
      if (snapshot) {
        let step = 0;
        let processed = 0;
        for (;;) {
          if (alive.current) setNotice({ text: `已处理 ${n.format(processed)} / ${n.format(info.eligible_count)} 项…`, tone: "success" });
          const payload = { ...request, snapshot, preview: info.preview, step };
          const submit = () => api("conflict-workspace-apply", payload) as Promise<BatchProgress>;
          const result = await submit().catch((error) => {
            if (error instanceof RequestRejected) throw error;
            return submit();
          });
          applied = result.updated;
          skipped = preSkipped + result.changed + result.unavailable;
          processed = result.processed;
          if (result.done) break;
          if (result.next_step == null || result.next_step <= step) throw new Error("Missing batch progress");
          step = result.next_step;
        }
      } else {
        for (let index = 0; index < eligible.length; index += batchLimit) {
          if (!row && alive.current) setNotice({
            text: `正在提交 ${n.format(Math.min(index + batchLimit, eligible.length))} / ${n.format(eligible.length)} 项…`,
            tone: "success",
          });
          const result = await api("conflict-workspace-apply", { ...request, items: eligible.slice(index, index + batchLimit) }) as Outcome;
          applied += result.updated;
          skipped += result.changed + result.unavailable;
        }
      }
      setRowDetail(undefined);
      if (row) {
        setPicked((current) => {
          const next = new Map(current);
          next.delete(row.id);
          return next;
        });
        setSelection(undefined);
      } else clearPicks();
      setNotice({
        text: `${actionLabels[choice]}：已更新 ${n.format(applied)} 项，跳过 ${n.format(skipped)} 项。`,
        tone: applied > 0 ? "success" : "error",
      });
      onChanged();
    } catch {
      setNotice({ text: confirmed
        ? `${row ? "提交" : "批量提交"}中断，已确认更新 ${n.format(applied)} 项。请查看刷新后的记录再决定是否重试。`
        : snapshot ? "无法检查筛选结果。请重新选择后再试。" : "无法检查所选记录。请重新读取后再试。", tone: "error" });
      if (confirmed) {
        clearPicks();
        setRowDetail(undefined);
        onChanged();
      } else if (snapshot) clearPicks();
    } finally { setActing(false); }
  }

  function turnPage(next: number) {
    setOffset(next);
    tools.current?.scrollIntoView({ block: "nearest" });
  }

  const currentDetail = rowDetail && page.rows.find(row => row.id === rowDetail.id
    && row.run === rowDetail.run && row.decision === rowDetail.decision && row.revision === rowDetail.revision);
  const detailActions = currentDetail ? actionsFor(currentDetail, view) : [];
  const hasRows = !error && page.rows.length > 0;
  const showBatch = hasRows && selectedCount > 0 && !!batchActions[view]?.length;
  return <div className="cw-records">
    <div className="cw-list-tools" ref={tools}>
      {view === "manual" ? <div className="cw-type-filter" role="group" aria-label="按冲突类型筛选">
        {filters.map(([value, label]) => <button key={value} type="button" aria-pressed={reason === value}
          disabled={acting} onClick={() => {
            if (value !== reason) { setReason(value); setOffset(0); clearPicks(); clearFeedback(); }
          }}>{label}</button>)}
      </div> : <span>{view === "transfers" ? "按运行追查下载问题" : `${n.format(page.total)} 项`}</span>}
      <label className="cw-page-size">每页 <select value={size} aria-label={`${viewLabels[view]}每页显示条数`}
        disabled={acting} onChange={(event) => { setSize(Number(event.target.value)); setOffset(0); }}>
        {pageSizes.map((value) => <option key={value} value={value}>{value}</option>)}
      </select> 条</label>
    </div>
    {error ? <div className="cw-feedback tone-error" role="alert">无法读取记录。<button className="cw-link" type="button"
      onClick={() => setReadVersion((value) => value + 1)}>重新读取</button></div>
      : loading && page.rows.length === 0 ? <div className="cw-empty" role="status"><LoaderCircle size={18} />正在读取记录…</div>
      : page.rows.length === 0 ? <Empty>{reason ? "当前筛选没有匹配的文件" : noRows[view]}</Empty>
      : <>
        {batchActions[view] && <div className="cw-selection">
          {!!selectable.length && <label><input ref={selectedAll} type="checkbox" checked={allPage} disabled={busy}
            onChange={(event) => updatePicks(selectable, event.target.checked)} />全选本页</label>}
          {page.total > page.rows.length && !selection && <button type="button" className="cw-link" disabled={busy}
            onClick={() => void selectFilter()}>选择当前筛选全部</button>}
        </div>}
        <div className="cw-rows" aria-busy={busy}>
          {page.rows.map((row) => <RowButton key={row.id} row={row} view={view} checked={markedOnPage.has(row.id)}
            toggle={selectable.includes(row) ? (checked) => updatePicks([row], checked) : undefined}
            onClick={() => { clearFeedback(); setRowDetail(row); }} disabled={busy} />)}
        </div>
      </>}
    {(showBatch || (notice && !rowDetail)) && <div className="cw-dock">
      {!rowDetail && notice && <div className={`cw-feedback tone-${notice.tone}`}>
        <div role="status">
          {notice.text}
          {review && <ul className="cw-review">
            {(Object.keys(reviewLabels) as (keyof Review)[]).filter((key) => review[key] > 0)
              .map((key) => <li key={key}>{n.format(review[key])} 项{reviewLabels[key]}</li>)}
          </ul>}
        </div>
        {!acting && <button type="button" className="cw-link" aria-label="收起处理结果" onClick={clearFeedback}><X size={16} /></button>}
      </div>}
      {showBatch && <div className="cw-batch" role="group" aria-label="批量操作">
        <div className="cw-batch-selection">
          <strong className="cw-selected-count">已选 {n.format(selectedCount)} 项</strong>
          <button type="button" className="cw-link" disabled={acting} onClick={() => {
            clearPicks(); clearFeedback();
          }}>清除选择</button>
        </div>
        <div className="cw-batch-actions">{batchActions[view]?.map((choice) => <button key={choice} type="button"
          className={`cw-button ${choice === "verify" || choice === "review" ? "cw-primary" : ""}`} disabled={busy}
          onClick={() => void act(choice)}>{actionLabels[choice]}</button>)}</div>
      </div>}
    </div>}
    {hasRows && <div className="cw-pager">
      <span>第 {n.format(page.offset + 1)}–{n.format(page.offset + page.rows.length)} 项 / 共 {n.format(page.total)} 项</span>
      <div>
        <button type="button" className="cw-button" disabled={busy || page.offset === 0}
          onClick={() => turnPage(Math.max(0, page.offset - size))}><ChevronLeft size={15} />上一页</button>
        <button type="button" className="cw-button" disabled={busy || page.offset + size >= page.total}
          onClick={() => turnPage(page.offset + size)}>下一页<ChevronRight size={15} /></button>
      </div>
    </div>}
    {rowDetail && <Modal title={fileName(rowDetail)} caption={viewLabels[view]} onClose={() => { if (!acting) setRowDetail(undefined); }}>
      <span className={`cw-badge cw-state-${rowDetail.decision}`}>{view === "hidden" ? "已隐藏" : statusLabel(rowDetail)}</span>
      <DetailFields row={rowDetail} />
      {onOpenRun && rowDetail.run && <button type="button" className="cw-link" onClick={() => onOpenRun(id, rowDetail.run)}>
        查看关联运行<ArrowUpRight size={16} />
      </button>}
      {!busy && !currentDetail && !error && <p role="status">这条记录已变化或不在当前页，请关闭详情后重新选择。</p>}
      {error && <p role="status">无法刷新此记录，请关闭详情后重新读取。</p>}
      {!error && currentDetail?.decision === "allow_delete" && <p className="cw-safety">下次正式备份复核通过后，只删除此文件。</p>}
      {!!detailActions.length && currentDetail && <div className="cw-detail-actions">
        {detailActions.map((choice) => <button type="button" key={choice}
          className={`cw-button ${choice === "verify" ? "cw-primary" : choice === "allow-delete" ? "cw-danger" : ""}`}
          disabled={busy || error} onClick={() => void act(choice, currentDetail)}>
          {choice === "open" && rowDetail.decision === "allow_delete" ? "撤回放行" : actionLabels[choice]}
        </button>)}
      </div>}
      {notice && <div className={`cw-feedback tone-${notice.tone}`} role="status">{notice.text}</div>}
    </Modal>}
  </div>;
}

function RecoveryRecords({ api, count, globalRevision, onChanged, onOpenRun }: {
  api: Api; count: number; globalRevision?: number; onChanged: () => void; onOpenRun?: OpenRun;
}) {
  const confirm = useConfirm();
  const [cursors, setCursors] = useState<(null | number)[]>([null]);
  const [page, setPage] = useState<{ rows: Row[]; more: boolean }>({ rows: [], more: false });
  const [focused, focus] = useState<Row>();
  const [loading, setLoading] = useState(true);
  const [acting, setActing] = useState(false);
  const [message, setMessage] = useState<Feedback>();
  const [revision, setRevision] = useState(0);
  const rereadId = useRef<number | undefined>(undefined);
  const before = cursors.at(-1) ?? null;
  const validFocus = focused && page.rows.some((row) => row.id === focused.id && row.run === focused.run
    && row.revision === focused.revision);
  function reread() {
    rereadId.current = focused?.id;
    setMessage(undefined);
    setLoading(true);
    setRevision((value) => value + 1);
  }
  useEffect(() => {
    let alive = true;
    setLoading(true);
    api("cleanup-recovery-list", { before })
      .then((result) => {
        if (!alive) return;
        const latest = result as typeof page;
        setPage(latest);
        if (!latest.rows.length && before !== null) {
          focus(undefined);
          rereadId.current = undefined;
          setCursors([null]);
          return;
        }
        if (rereadId.current !== undefined) {
          const row = latest.rows.find((item) => item.id === rereadId.current);
          rereadId.current = undefined;
          focus(row);
          if (!row) setMessage({ text: "这条恢复提示已不在此页。", tone: "success" });
        }
      })
      .catch(() => { if (alive) setMessage({ text: "无法读取恢复记录。", tone: "error" }); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [api, before, count, revision, globalRevision]);

  async function acknowledge(row: Row) {
    const check = cloudRecovery(row) ? "已在 iCloud 照片及「最近删除」核对云端资产"
      : row.recovery_paths?.length ? "已核对恢复清单，并处理需要恢复的文件" : "已核对本地文件及隔离目录";
    if (!await confirm(`请确认${check}。此操作只关闭提示，不移动或删除文件。`,
      { title: "关闭恢复提示？", action: "确认已处理" })) return;
    setActing(true);
    try {
      await api("cleanup-recovery-ack", { id: row.id, run: row.run, revision: row.revision });
      focus(undefined);
      setMessage({ text: "已关闭该清理恢复提示。", tone: "success" });
      if (page.rows.length === 1 && !page.more) setCursors((value) => value.length > 1 ? value.slice(0, -1) : value);
      setRevision((value) => value + 1);
      onChanged();
    } catch {
      setMessage({ text: "无法关闭提示，请重新读取记录后核对。", tone: "error" });
    } finally { setActing(false); }
  }

  return <section className="cw-inline-section">
    <div className="cw-inline-heading"><h3>清理恢复</h3><span className="cw-badge">{n.format(count)} 项待核查</span></div>
    <p className="cw-inline-note">恢复清单独立于任务。改目录或删除任务后，仍可在这里查看。</p>
    {message && <p className={`cw-feedback tone-${message.tone}`} role="status">{message.text}
      {message.tone === "error" && <button type="button" className="cw-link" onClick={reread}>重新读取</button>}
    </p>}
    {loading && !page.rows.length && <div className="cw-empty" role="status">正在读取恢复记录…</div>}
    {!loading && !page.rows.length && before === null && !message && <Empty>当前没有清理恢复记录</Empty>}
    {page.rows.map((row) => <RowButton key={row.id} row={row} view="recovery" disabled={acting || loading} onClick={() => focus(row)} />)}
    {(cursors.length > 1 || page.more) && <div className="cw-pager"><span>第 {cursors.length} 页</span><div>
      <button className="cw-button" type="button" disabled={loading || acting || cursors.length === 1}
        onClick={() => setCursors((value) => value.slice(0, -1))}>上一页</button>
      <button className="cw-button" type="button" disabled={loading || acting || !page.more || !page.rows.length}
        onClick={() => setCursors((value) => [...value, page.rows.at(-1)!.id])}>下一页</button>
    </div></div>}
    {focused && <Modal title={fileName(focused)} caption="清理恢复" onClose={() => focus(undefined)}>
      <DetailFields row={focused} />
      {message?.tone === "error" && <p className="cw-feedback tone-error" role="alert">{message.text}</p>}
      <div className="cw-detail-actions">
        {focused.task_id && focused.run && onOpenRun && <button type="button" className="cw-link"
          onClick={() => onOpenRun(focused.task_id!, focused.run)}>查看关联运行<ArrowUpRight size={16} /></button>}
        {(!validFocus || message?.tone === "error") && <button className="cw-button" type="button"
          disabled={acting || loading} onClick={reread}>重新读取</button>}
        <button className="cw-button cw-primary" type="button" disabled={acting || loading || !validFocus || message?.tone === "error"}
          onClick={() => void acknowledge(focused)}>确认已处理</button>
      </div>
    </Modal>}
  </section>;
}

type WorkspaceProps = {
  api: Api;
  tasks: ConflictTask[];
  recoveryCount: number;
  recoveryRevision?: number;
  initialTaskId?: string;
  initialSection?: "manual" | "queue" | "imports" | "cleanup";
  onChange?: () => void;
  onOpenRun?: OpenRun;
};
type ScopedProps = Omit<WorkspaceProps, "tasks" | "initialTaskId"> & { task: ConflictTask };

function TaskWorkspace({ api, task, initialSection, recoveryCount, recoveryRevision, onChange, onOpenRun }: ScopedProps) {
  const confirm = useConfirm();
  const [counts, setCounts] = useState<Counts>();
  const [readError, setReadError] = useState(false);
  const [revision, setRevision] = useState(0);
  const [folds, setFolds] = useState(new Set<string>(initialSection && initialSection !== "manual" ? [initialSection] : []));
  const [visited, setVisited] = useState(folds);
  const [hidden, setHidden] = useState(initialSection === "imports" && !task.imports && !!task.hidden);
  const [working, setWorking] = useState(false);
  const [notice, setNotice] = useState<Feedback>();
  const hiddenHeading = useRef<HTMLHeadingElement>(null);
  const shortcutFold = useRef<HTMLElement>(null);
  const shortcutDone = useRef(false);
  const [manualLoaded, finishManual] = useState(false);
  const markManualLoaded = useCallback(() => finishManual(true), []);
  const { id, version, revision: latest } = task;
  const alive = useRef(false);

  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);
  useEffect(() => {
    let current = true;
    setReadError(false);
    api("conflict-workspace-counts", { task_id: id, version })
      .then((result) => { if (current) setCounts(result as Counts); })
      .catch(() => { if (current) setReadError(true); });
    return () => { current = false; };
  }, [api, id, version, latest, revision]);
  useEffect(() => {
    if (hidden) hiddenHeading.current?.scrollIntoView({ block: "nearest" });
  }, [hidden]);

  useEffect(() => {
    if (manualLoaded && !shortcutDone.current && shortcutFold.current) {
      shortcutDone.current = true;
      shortcutFold.current.scrollIntoView({ block: "start" });
    }
  }, [manualLoaded]);

  function toggle(name: string) {
    setVisited((current) => new Set(current).add(name));
    setFolds((current) => {
      const next = new Set(current);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  }
  function changed() {
    setRevision((value) => value + 1);
    onChange?.();
  }
  function list(view: View) {
    return <RecordList view={view} api={api} task={task} revision={revision} onChanged={changed} onOpenRun={onOpenRun}
      onLoad={view === "manual" ? markManualLoaded : undefined} />;
  }
  function summary(count: number | undefined, label: string, empty: string) {
    return count === undefined ? "展开查看" : count ? `${n.format(count)} 项${label}` : empty;
  }
  async function discardBatches() {
    const batches = counts?.batch_tokens;
    if (!batches?.length) return;
    if (!await confirm(`放弃当前这 ${n.format(batches.length)} 个未完成批次？已提交的变更会保留。`,
      { title: "放弃剩余批量操作？", action: "放弃剩余操作" })) return;
    setWorking(true);
    try {
      const { cleared } = await api("conflict-workspace-discard", { task_id: id, version, batches }) as { cleared: number };
      setNotice({ text: cleared ? `已放弃 ${n.format(cleared)} 个批次的剩余操作。已提交的变更保留。` : "这些批次已结束或失效。", tone: "success" });
      changed();
    } catch {
      setNotice({ text: "无法放弃批次，请重新读取后再试。", tone: "error" });
    } finally { setWorking(false); }
  }
  function revealHidden() {
    setHidden((value) => !value || !folds.has("imports"));
    setVisited((current) => new Set(current).add("imports"));
    setFolds((current) => new Set(current).add("imports"));
  }
  async function verifyTask() {
    const all = counts?.verify_all;
    if (!all || working) return;
    setWorking(true);
    setNotice(undefined);
    try {
      const accepted = await confirm(
        `下次备份将读取「${task.title}」全部 ${n.format(all.count)} 项符合条件的云端原件，逐字节比对。包含可核验的待处理文件和报「内容不同」的实况 MOV；实况 MOV 仅容器时间不同的副本不会获得清理资格。不会覆盖文件。`,
        { action: "核验符合条件的文件" },
      );
      if (!accepted || !alive.current) return;
      const result = await api("conflict-verify-all", { task_id: id, version, ...all }) as { updated: number };
      setNotice({ text: `已将 ${n.format(result.updated)} 项加入核验队列。`, tone: "success" });
      changed();
    } catch {
      setNotice({ text: "核验范围已变化，请重新读取数量后再试。", tone: "error" });
      setRevision((value) => value + 1);
    } finally { setWorking(false); }
  }
  async function clearHistory() {
    const accepted = await confirm("只清空此任务已结束的冲突记录；待办、处理队列以及照片会保留。", {
      action: "清空已结束记录", danger: true,
    });
    if (!accepted || !alive.current) return;
    setWorking(true);
    try {
      const result = await api("conflict-clear", { task_id: id, version }) as { cleared: number };
      setNotice({ text: `已清空 ${n.format(result.cleared)} 条已结束记录。`, tone: "success" });
      changed();
    } catch {
      setNotice({ text: "无法清空已结束记录，请重新读取后再试。", tone: "error" });
    } finally { setWorking(false); }
  }

  const imports = counts?.imports ?? task.imports;
  const hiddenCount = counts?.hidden ?? task.hidden;
  const cleanup = counts?.cleanup;
  const pending = counts?.cleanup_pending ?? task.cleanupPending;
  const pendingTotal = cleanupPendingTotal(pending);
  const pendingSummary = pending && [
    pending.local ? `本地删除 ${n.format(pending.local)} 项` : "",
    pending.cloud ? `云端删除 ${n.format(pending.cloud)} 项` : "",
    pending.isolation ? `隔离 ${n.format(pending.isolation)} 项` : "",
  ].filter(Boolean).join("、");
  const cleanupSummary = [
    pendingTotal ? `待执行：${pendingSummary}` : "",
    cleanup !== undefined && cleanup - pendingTotal > 0 ? `${n.format(cleanup - pendingTotal)} 项其他记录` : "",
    recoveryCount ? `${n.format(recoveryCount)} 项清理中断待核查` : "",
  ].filter(Boolean).join(" · ") || summary(cleanup, "待处理", "没有待复核的清理");
  return <>
    <section className="cw-section" aria-label="人工待办">
      <div className="cw-section-head"><h2>需要你决定</h2>
        {counts && <span className="cw-badge cw-counter">{n.format(counts.manual ?? 0)} 项</span>}
      </div>
      {(counts?.unfinished_batches ?? 0) > 0 && <div className="cw-feedback" role="status">
        本任务有 {n.format(counts!.unfinished_batches!)} 个尚未完成的跨页批次。
        <button className="cw-link" type="button" disabled={working}
          onClick={() => void discardBatches()}>放弃剩余批次</button>
      </div>}
      <div className="cw-card">{list("manual")}</div>
    </section>
    <section className="cw-section" aria-label="核验与恢复">
      <div className="cw-section-head"><h2>核验与恢复</h2></div>
      {readError && <div className="cw-feedback tone-error" role="alert">无法读取各区域数量。
        <button className="cw-link" type="button" onClick={() => setRevision((value) => value + 1)}>重新读取</button>
      </div>}
      {notice && <p className={`cw-feedback tone-${notice.tone}`} role="status">{notice.text}</p>}
      <div className="cw-card cw-folds">
        <Fold icon={ListChecks} title="处理队列" target={initialSection === "queue" ? shortcutFold : undefined}
          description={summary(counts?.queue ?? task.queued, "已安排或执行中", "没有普通排队操作")
            + (pendingTotal ? " · 待执行的清理见下方" : "")}
          open={folds.has("queue")} onToggle={() => toggle("queue")}>
          {visited.has("queue") && list("queue")}
        </Fold>
        <Fold icon={FolderOpen} title="已有文件待核验" target={initialSection === "imports" ? shortcutFold : undefined}
          description={`${summary(imports, "待核验", "没有待核验文件")} · 隐藏只收起提示`}
          open={folds.has("imports")} onToggle={() => toggle("imports")}
          extra={<button className="cw-link cw-hidden-link" type="button" aria-expanded={folds.has("imports") && hidden}
            onClick={revealHidden}><EyeOff size={16} />已隐藏{hiddenCount !== undefined ? ` ${n.format(hiddenCount)}` : ""}</button>}>
          <div className="cw-inline-intro">
            <p>同名、同大小不代表文件已核验。未处理的文件会保留，其他备份照常进行。</p>
            {counts?.verify_all && <button className="cw-button" type="button" disabled={working} onClick={() => void verifyTask()}>
              核验本任务符合条件的 {n.format(counts.verify_all.count)} 项
            </button>}
          </div>
          {visited.has("imports") && list("imports")}
          {hidden && <div className="cw-inline-section">
            <div className="cw-inline-heading"><h3 ref={hiddenHeading}>已隐藏提示</h3></div>
            <p className="cw-inline-note">恢复提示只改变可见性。</p>
            {list("hidden")}
          </div>}
        </Fold>
        <Fold icon={Shield} title="清理与恢复" target={initialSection === "cleanup" ? shortcutFold : undefined}
          description={cleanupSummary}
          open={folds.has("cleanup")} onToggle={() => toggle("cleanup")}>
          <p className="cw-inline-note">批量复核只查看各项状态，不会排队或删除。需放行本地删除时，请在文件详情逐条确认；执行前可撤回。需要完整云端清单的规则，清单不全时不会执行。</p>
          {visited.has("cleanup") && list("cleanup")}
          {visited.has("cleanup") && recoveryCount > 0 && <RecoveryRecords api={api} count={recoveryCount} globalRevision={recoveryRevision} onOpenRun={onOpenRun} onChanged={changed} />}
        </Fold>
        {((counts?.transfers ?? 0) > 0 || visited.has("transfers")) && <Fold icon={Cloud} title="下载未完成"
          description={summary(counts?.transfers, "未完成 · 下次备份重试", "没有待重试的下载")}
          open={folds.has("transfers")} onToggle={() => toggle("transfers")}>
          {visited.has("transfers") && list("transfers")}
        </Fold>}
        <Fold icon={History} title="已结束记录" description={summary(counts?.history ?? task.history, "已结束", "没有已结束记录")}
          open={folds.has("history")} onToggle={() => toggle("history")}
          extra={!!(counts?.history ?? task.history) && <button className="cw-link" type="button" disabled={working}
            onClick={() => void clearHistory()}>清空已结束记录</button>}>
          {visited.has("history") && list("history")}
        </Fold>
      </div>
    </section>
  </>;
}

export function ConflictWorkspace({ api, tasks, recoveryCount, recoveryRevision, initialTaskId, initialSection, onChange, onOpenRun }: WorkspaceProps) {
  const [selected, select] = useState(initialTaskId ?? "");
  const [recoveryOpen, setRecoveryOpen] = useState(initialSection === "cleanup");
  useEffect(() => { select(initialTaskId ?? ""); }, [initialTaskId]);
  const countField = initialSection === "queue" ? "queued" : initialSection === "imports" ? "imports" : "manual";
  const countLabel = countField === "queued" ? "处理队列" : "人工待办";
  const [followShortcut, setFollowShortcut] = useState(true);
  useEffect(() => { setFollowShortcut(true); }, [initialTaskId, initialSection]);
  const active = tasks.find((task) => task.id === selected)
    ?? (initialSection === "cleanup" ? tasks.find(task => cleanupPendingTotal(task.cleanupPending)) : undefined)
    ?? tasks.find((task) => task[countField])
    ?? (initialSection === "imports" ? tasks.find(task => task.hidden) : undefined)
    ?? tasks.find((task) => task.manual || task.imports || task.queued)
    ?? tasks[0];
  useEffect(() => {
    if (active && !tasks.some((task) => task.id === selected)) select(active.id);
  }, [active, selected, tasks]);
  return <div className="cw-workspace">
    {active && <>
      <div className="cw-task-band">
        <span className="cw-icon cw-task-icon"><Cloud size={21} /></span>
        <div className="cw-task-copy"><strong>{active.title}</strong><small>{active.email}</small></div>
        <label className="cw-task-picker">备份任务 <select value={active.id} aria-label="按任务筛选"
          onChange={(event) => { select(event.target.value); setFollowShortcut(false); }}>
          {tasks.map((task) => {
            const pending = cleanupPendingTotal(task.cleanupPending);
            return <option value={task.id} key={task.id}>{task.title} · {initialSection === "cleanup"
              ? `待执行清理 ${n.format(pending)} 项`
              : initialSection === "imports" ? `待核验 ${n.format(task.imports ?? 0)} 项 · 已隐藏 ${n.format(task.hidden ?? 0)} 项`
              : `${countLabel} ${n.format(task[countField] ?? 0)} 项${pending ? ` · 待执行清理 ${n.format(pending)} 项` : ""}`}</option>;
          })}
        </select></label>
      </div>
      <TaskWorkspace key={`${active.id}:${active.version}:${followShortcut ? initialSection ?? "" : ""}`} task={active} api={api}
        initialSection={followShortcut ? initialSection : undefined} recoveryCount={recoveryCount} recoveryRevision={recoveryRevision} onChange={onChange} onOpenRun={onOpenRun} />
    </>}
    {!active && <div className="cw-card"><Empty>没有备份任务。添加任务后，可在这里处理文件和核验记录。</Empty></div>}
    {!active && recoveryCount > 0 && <div className="cw-card">
      <Fold icon={Archive} title="清理与恢复" description={`${n.format(recoveryCount)} 项清理中断待核查`}
        open={recoveryOpen} onToggle={() => setRecoveryOpen((value) => !value)}>
        {recoveryOpen && <RecoveryRecords api={api} count={recoveryCount} globalRevision={recoveryRevision} onOpenRun={onOpenRun} onChanged={() => onChange?.()} />}
      </Fold>
    </div>}
  </div>;
}
