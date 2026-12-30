import { useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, ArrowDownToLine, ArrowRight, ChevronRight, Clock, List, RefreshCw, Search, Terminal, Trash2 } from "lucide-react";
import { gatewaySignal, rejectGatewayAccess } from "./gatewayAccess";
import "./RunLogsPanel.css";

export type RunSummary = {
  scope: "full" | "partial" | "incomplete" | "baseline";
  scope_label: string;
  scope_reasons: string[];
  cloud_total: number | null;
  downloaded: number;
  files_downloaded?: number;
  skipped: number;
  failed_assets?: number;
  pending_import?: number;
  conflict_count?: number;
  rebuilt_bound?: number;
  deleted: number;
  quarantined?: number;
  cleanup_held?: number;
  cleanup_notice?: string;
  errors: number;
  duration_sec: number;
  completed_traversal: boolean;
};

const categoryLabels = {
  all: "全部",
  download: "下载",
  skip: "跳过",
  delete: "清理",
  auth: "认证",
  error: "错误",
  system: "系统",
} as const;

type Category = keyof typeof categoryLabels;
type MediaHttp = {
  status: number;
  kind: "asset" | "live";
  version: string;
  file: string;
};
type LogRow = {
  seq: number;
  at: number;
  level: string;
  category: Exclude<Category, "all">;
  message: string;
  media_http?: MediaHttp;
};
type LogPage = {
  rows: LogRow[];
  counts: Partial<Record<Exclude<Category, "all">, number>>;
  truncated: boolean;
  history_pruned?: boolean;
};
type RunMetadata = {
  actionLabel: string;
  stage: string;
  stageLabel: string;
  started: number;
  taskLabel?: string;
};
type RunLogsProps = {
  runId: string;
  active?: boolean;
  run?: RunMetadata;
  title?: string;
  summary?: RunSummary | null;
  onConflicts?: () => void;
  onClear?: () => void;
  clearing?: boolean;
  refreshKey?: number;
};
type RequestIssue = {
  row: LogRow;
  media: MediaHttp;
};

export function runTone(stage?: string) {
  if (stage === "running") return "info";
  if (stage === "completed") return "ok";
  if (stage && [
    "failed", "launch_failed", "event_write_failed", "storage_lost",
    "timeout", "incomplete", "network", "service", "limited",
  ].includes(stage)) return "bad";
  return "warn";
}

const headers = { "Content-Type": "application/json", "X-PhotoJetty": "1" };
const number = new Intl.NumberFormat("zh-CN");
const time = new Intl.DateTimeFormat("zh-CN", { timeStyle: "medium", hour12: false });
const dateTime = new Intl.DateTimeFormat("zh-CN", { dateStyle: "medium", timeStyle: "medium", hour12: false });
const categories = Object.keys(categoryLabels) as Category[];
const pageLimit = 200;

function fmtDuration(sec: number) {
  const seconds = Math.round(sec);
  if (!Number.isFinite(seconds) || seconds <= 0) return "<1 秒";
  const minutes = Math.floor(seconds / 60);
  if (minutes === 0) return `${seconds} 秒`;
  if (minutes < 60) return `${minutes} 分${seconds % 60 ? ` ${seconds % 60} 秒` : ""}`;
  return `${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分`;
}

function formatComponent(kind: string, version: string) {
  const sizes: Record<string, string> = {
    original: "原始版本",
    adjusted: "编辑版本",
    alternative: "备用版本",
    medium: "中等尺寸",
    thumb: "缩略尺寸",
    small: "缩略尺寸",
  };
  return `${kind === "live" ? "实况动态" : "媒体"} · ${sizes[version] ?? version}`;
}

function exitCode(rows: LogRow[]) {
  for (let i = rows.length - 1; i >= 0; i--) {
    const match = rows[i].message.match(/^引擎(?:步骤完成|异常退出)（action=\w+, exit=(-?\d+)）$/);
    if (match) return match[1];
  }
}

async function readLogPage(runId: string, cursor: { after?: number; before?: number } = {}): Promise<LogPage> {
  const response = await fetch(import.meta.env.BASE_URL + "api/run-logs", {
    method: "POST",
    headers,
    signal: gatewaySignal,
    body: JSON.stringify({ run_id: runId, limit: pageLimit, ...cursor }),
  });
  rejectGatewayAccess(response, "application/json");
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

function Metric({ label, value, detail, tone }: {
  label: string;
  value: string | number;
  detail?: string;
  tone?: "bad" | "warn";
}) {
  return (
    <div className="rl-metric" data-tone={tone}>
      <dt>{label}</dt>
      <dd>{typeof value === "number" ? number.format(value) : value}</dd>
      {detail && <dd className="rl-metric-note">{detail}</dd>}
    </div>
  );
}

function RunCoverage({ summary, run, code, onErrors, onConflicts }: {
  summary: RunSummary | null | undefined;
  run?: RunMetadata;
  code?: string;
  onErrors: () => void;
  onConflicts?: () => void;
}) {
  if (!summary && code === undefined) return null;
  return (
    <div className="rl-overview" role="group" aria-label="运行结果">
      {summary && (
        <dl className="rl-metrics">
          {summary.cloud_total !== null && <Metric label="云端范围" value={summary.cloud_total} />}
          {summary.scope === "baseline" ? (
            <Metric label="已绑定文件" value={summary.rebuilt_bound ?? 0} />
          ) : (
            <>
              <Metric label="新下载" value={summary.downloaded}
                detail={summary.files_downloaded != null && summary.files_downloaded > summary.downloaded
                  ? `${number.format(summary.files_downloaded)} 个文件` : undefined} />
              <Metric label="已跳过" value={summary.skipped} />
              {summary.pending_import != null && (
                <Metric label="已有资产待核验" value={summary.pending_import}
                  tone={summary.pending_import > 0 ? "warn" : undefined} />
              )}
              {summary.failed_assets != null && (
                <Metric label="未备份完整" value={summary.failed_assets}
                  tone={summary.failed_assets > 0 ? "bad" : undefined} />
              )}
            </>
          )}
        </dl>
      )}
      <div className="rl-summary-meta">
        {summary && (
          <>
            <span className={`pill ${summary.scope === "incomplete" || summary.scope === "partial" ? "warn" : "info"}`}>
              {summary.scope_label}
            </span>
            <span className="rl-meta-item"><Clock size={13} aria-hidden="true" />{fmtDuration(summary.duration_sec)}</span>
            {!!summary.quarantined && <span>已隔离 {number.format(summary.quarantined)}</span>}
            {!!summary.cleanup_held && <span>清理待核对 {number.format(summary.cleanup_held)}</span>}
            {summary.deleted > 0 && <span>已清理 {number.format(summary.deleted)}</span>}
            <button type="button" className="rl-text-action" onClick={onErrors} disabled={summary.errors === 0}>
              错误 {number.format(summary.errors)}
            </button>
          </>
        )}
        {code !== undefined && <span>引擎退出码 <code>{code}</code></span>}
      </div>
      {code === "0" && run?.stage === "incomplete" && (
        <p className="rl-status-note">引擎正常退出，但任务仍有资产或范围未备份完整。</p>
      )}
      {summary && (
        <>
          {summary.cleanup_notice && <p className="rl-status-note"><strong>清理未完成：</strong>{summary.cleanup_notice}</p>}
          {summary.scope_reasons.length > 0 && <p className="rl-hint">{summary.scope_reasons.join(" · ")}</p>}
          {!!summary.conflict_count && (
            <div className="rl-conflict-link">
              <span>本次运行记录了 {number.format(summary.conflict_count)} 项文件异常</span>
              {onConflicts && (
                <button type="button" className="rl-text-action" onClick={onConflicts}>
                  前往冲突处理 <ArrowRight size={14} aria-hidden="true" />
                </button>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}

function RequestIssues({ issues, onLocate }: { issues: RequestIssue[]; onLocate: (row: LogRow) => void }) {
  return (
    <details className="rl-diagnostics">
      <summary>
        <span className="rl-diagnostics-icon"><AlertTriangle size={17} aria-hidden="true" /></span>
        <span className="rl-diagnostics-title">
          <strong>请求异常 · {number.format(issues.length)} 条日志</strong>
          <small>HTTP {issues[0].media.status} · {issues[0].media.file}</small>
        </span>
        <ChevronRight className="rl-disclosure" size={16} aria-hidden="true" />
      </summary>
      <p className="rl-hint">以下状态来自实际的媒体请求响应；重试后仍可能备份成功。</p>
      <ul className="rl-issues">
        {issues.map(({ row, media }) => (
          <li key={row.seq}>
            <span className="pill bad">HTTP {media.status}</span>
            <div className="rl-issue-text">
              <strong>{media.file}</strong>
              <small>{formatComponent(media.kind, media.version)} · 请求下载内容</small>
            </div>
            <time>{time.format(row.at * 1000)}</time>
            <button type="button" className="rl-text-action" onClick={() => onLocate(row)}>定位</button>
          </li>
        ))}
      </ul>
    </details>
  );
}

export function RunLogsPanel(props: RunLogsProps) {
  return <RunLogDetails key={props.runId} {...props} />;
}

function RunLogDetails({
  runId,
  active = false,
  run,
  title,
  summary,
  onConflicts,
  onClear,
  clearing = false,
  refreshKey = 0,
}: RunLogsProps) {
  const [logs, setLogs] = useState<LogPage>({ rows: [], counts: {}, truncated: false });
  const [category, setCategory] = useState<Category>("all");
  const [query, setQuery] = useState("");
  const [raw, setRaw] = useState(false);
  const [locateSeq, setLocateSeq] = useState<number | null>(null);
  const [loading, setLoading] = useState(Boolean(runId));
  const [error, setError] = useState("");
  const [exportError, setExportError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const table = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!runId) return;
    let disposed = false;
    let timer: number | undefined;
    let observed: LogRow[] = [];
    let hasSnapshot = false;

    async function update() {
      if (!hasSnapshot) setLoading(true);
      try {
        const after = observed.at(-1)?.seq;
        const page = await readLogPage(runId, after ? { after } : {});
        if (disposed) return;
        // A linked run outside the current page can disappear in another window.
        if (after && !Object.values(page.counts).some(Boolean)) observed = [];
        let counts = page.counts;
        let truncated = page.truncated;
        if (!after) {
          const pages = [page.rows];
          let oldest = page.rows;
          while (oldest.length === pageLimit && oldest[0].seq > 1) {
            const prev = await readLogPage(runId, { before: oldest[0].seq });
            if (disposed) return;
            oldest = prev.rows;
            truncated ||= prev.truncated;
            pages.push(oldest);
          }
          observed = pages.reverse().flat();
        } else if (after && page.rows.length === pageLimit) {
          // The next poll may not be fast enough to keep up with live output.
          // Walk forward from the existing snapshot until the backlog drains.
          const batches = [page.rows];
          let newest = page.rows;
          while (newest.length === pageLimit) {
            const next = await readLogPage(runId, { after: newest[newest.length - 1].seq });
            if (disposed) return;
            newest = next.rows;
            counts = next.counts;
            truncated ||= next.truncated;
            batches.push(newest);
          }
          observed = [...observed, ...batches.flat()];
        } else {
          observed = [...observed, ...page.rows];
        }
        hasSnapshot = true;
        setLogs({ rows: observed, counts, truncated, history_pruned: page.history_pruned });
        setError("");
      } catch {
        if (!disposed) setError("无法读取运行明细日志，请刷新重试。");
      } finally {
        if (!disposed) {
          setLoading(false);
          if (active || (!run && observed.length)) {
            timer = window.setTimeout(() => void update(), active ? 2500 : 4000);
          }
        }
      }
    }

    void update();
    return () => {
      disposed = true;
      window.clearTimeout(timer);
    };
  }, [runId, active, refreshKey, refresh, !!run]);

  async function exportLogs(format: "text" | "jsonl") {
    const json = format === "jsonl";
    setExportError("");
    try {
      const response = await fetch(import.meta.env.BASE_URL + "api/run-logs-export", {
        method: "POST",
        headers,
        signal: gatewaySignal,
        body: JSON.stringify({ run_id: runId, format }),
      });
      rejectGatewayAccess(response, json ? "application/x-ndjson" : "text/plain");
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const blob = await response.blob();
      if (!blob.size) throw new Error("Empty log");
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `photojetty-${runId}.${json ? "jsonl" : "txt"}`;
      anchor.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      setExportError("导出失败，正在重新读取日志。");
      setRefresh(n => n + 1);
    }
  }

  const total = Object.values(logs.counts).reduce((sum, n) => sum + n, 0);
  const issues = useMemo<RequestIssue[]>(
    () => logs.rows.flatMap((row) => row.media_http ? [{ row, media: row.media_http }] : []).reverse(),
    [logs.rows],
  );
  const code = useMemo(() => exitCode(logs.rows), [logs.rows]);
  const filtered = useMemo(() => {
    const search = query.trim().toLocaleLowerCase();
    return logs.rows.filter((row) => (category === "all" || row.category === category) && (!search ||
      `${row.message} ${categoryLabels[row.category]} ${time.format(row.at * 1000)}`.toLocaleLowerCase().includes(search)));
  }, [logs.rows, category, query]);

  useEffect(() => {
    if (locateSeq === null) return;
    const row = table.current?.querySelector<HTMLElement>(`[data-seq="${locateSeq}"]`);
    row?.focus({ preventScroll: true });
    row?.scrollIntoView({ block: "nearest" });
  }, [locateSeq, raw, category, query]);

  function locate(row: LogRow) {
    setCategory(row.category);
    setQuery("");
    setRaw(false);
    const target = table.current?.querySelector<HTMLElement>(`[data-seq="${row.seq}"]`);
    if (locateSeq === row.seq && target) {
      target.focus({ preventScroll: true });
      target.scrollIntoView({ block: "nearest" });
    }
    setLocateSeq(row.seq);
  }

  function selectCategory(selected: Category, scroll = false) {
    setCategory(selected);
    setLocateSeq(null);
    if (scroll) {
      setQuery("");
      document.getElementById("rl-log-heading")?.scrollIntoView({ block: "nearest" });
    }
  }

  if (!runId) {
    return (
      <section className="rl-panel rl-empty-run" aria-label="运行详情">
        <div className="rl-empty-icon"><List size={23} aria-hidden="true" /></div>
        <h2>没有符合条件的运行</h2>
        <p>切换任务筛选，或在概览发起备份。</p>
        {onClear && <button type="button" className="rl-text-action rl-danger" disabled={clearing} onClick={onClear}>清空所有运行记录</button>}
      </section>
    );
  }

  return (
    <section className="rl-panel" aria-label="运行详情">
      <header className="rl-heading">
        <div>
          <h2>{run?.actionLabel ?? title ?? "运行详情"}</h2>
          <div className="rl-run-meta">
            {run?.taskLabel && <span>{run.taskLabel}</span>}
            {run && (
              <time dateTime={new Date(run.started * 1000).toISOString()}>{dateTime.format(run.started * 1000)}</time>
            )}
            <span title={runId}>运行编号 <code>{runId.slice(0, 8)}</code></span>
          </div>
        </div>
        {run && <span className={`pill ${runTone(run.stage)}`}>{run.stageLabel}</span>}
      </header>

      <RunCoverage summary={summary} run={run} code={code} onErrors={() => selectCategory("error", true)} onConflicts={onConflicts} />

      {!!issues.length && <RequestIssues issues={issues} onLocate={locate} />}

      <div className="rl-events" role="region" aria-labelledby="rl-log-heading">
        <div className="rl-events-title">
          <div>
            <h3 id="rl-log-heading">日志明细</h3>
            <span className="rl-hint">{number.format(filtered.length)} 条{category !== "all" || query.trim() ? ` / ${number.format(total)} 条留存` : "留存"}</span>
          </div>
          <div className="rl-actions">
            <button type="button" className="btn-ghost btn-sm" aria-pressed={raw} onClick={() => { setRaw(!raw); setLocateSeq(null); }}>
              {raw ? <List size={14} aria-hidden="true" /> : <Terminal size={14} aria-hidden="true" />}
              {raw ? "分类视图" : "原文视图"}
            </button>
            <button type="button" className="btn-ghost btn-sm" disabled={loading} onClick={() => setRefresh((n) => n + 1)}>
              <RefreshCw size={14} aria-hidden="true" /> 刷新
            </button>
          </div>
        </div>
        <div className="rl-toolbar">
          <div className="rl-categories" role="group" aria-label="日志分类">
            {categories.map((selected) => (
              <button type="button" key={selected} aria-pressed={category === selected} onClick={() => selectCategory(selected)}>
                {categoryLabels[selected]} <span>{number.format(selected === "all" ? total : logs.counts[selected] ?? 0)}</span>
              </button>
            ))}
          </div>
          <div className="rl-search">
            <Search size={15} aria-hidden="true" />
            <input type="search" aria-label="搜索日志" placeholder="文件名 / 错误码" value={query}
              onChange={(event) => { setQuery(event.currentTarget.value); setLocateSeq(null); }} />
          </div>
        </div>
        {error && <p role="alert" className="rl-error">{error}</p>}
        {logs.truncated && <p className="rl-hint">{logs.history_pruned ? "部分历史明细已按留存策略清理；页面和导出只包含仍留存的日志。" : "本次运行的明细达到留存上限；导出也只包含留存的日志。"}</p>}
        <div className="rl-view" ref={table} aria-label={raw ? "原文日志" : "分类日志"} tabIndex={0}>
          {!filtered.length ? (
            <p className="rl-log-empty">
              {loading ? "正在读取明细日志…" : error ? "暂时无法显示日志。" :
                total === 0 ? "本次运行没有留存的明细日志。" : "没有匹配的日志。"}
            </p>
          ) : raw ? (
            <pre>{filtered.map((row) => row.message).join("\n")}</pre>
          ) : (
            <ul className="rl-lines">
              {filtered.map((row) => (
                <li key={row.seq} tabIndex={-1} data-seq={row.seq} data-highlight={row.seq === locateSeq} className={`rl-line level-${row.level}`}>
                  <time dateTime={new Date(row.at * 1000).toISOString()}>{time.format(row.at * 1000)}</time>
                  <span className={`rl-log-tag tag-${row.category}`}>{categoryLabels[row.category] ?? row.category}</span>
                  <span className="rl-message">{row.message}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
      <footer className="rl-footer">
        <div className="rl-actions">
          <button type="button" className="btn-ghost btn-sm" disabled={loading || !!error || total === 0} onClick={() => void exportLogs("text")}>
            <ArrowDownToLine size={14} aria-hidden="true" /> 导出文本
          </button>
          <button type="button" className="btn-ghost btn-sm" disabled={loading || !!error || total === 0} onClick={() => void exportLogs("jsonl")}>
            <ArrowDownToLine size={14} aria-hidden="true" /> 导出 JSONL
          </button>
        </div>
        {onClear && (
          <button type="button" className="rl-text-action rl-danger" disabled={clearing || active} onClick={onClear}>
            <Trash2 size={14} aria-hidden="true" /> 清空所有运行记录
          </button>
        )}
        {exportError && <p role="alert" className="rl-error">{exportError}</p>}
      </footer>
    </section>
  );
}
