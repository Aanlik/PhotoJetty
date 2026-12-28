import { useEffect, useMemo, useRef, useState } from "react";
import { Download, RefreshCw, Search, Terminal, Trash2 } from "lucide-react";
import { gatewaySignal, rejectGatewayAccess } from "./gatewayAccess";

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
  conflicts?: {reason: string; path: string; expected: number | null; actual: number | null}[];
  rebuilt_bound?: number;
  deleted: number;
  quarantined?: number;
  cleanup_held?: number;
  cleanup_notice?: string;
  errors: number;
  duration_sec: number;
  completed_traversal: boolean;
};

type LogRow = {
  seq: number;
  run_id: string;
  at: number;
  level: string;
  category: string;
  message: string;
};

type LogCounts = {
  download: number;
  skip: number;
  delete: number;
  auth: number;
  error: number;
  system: number;
};

const CAT_LABELS: Record<string, string> = {
  all: "全部",
  download: "下载",
  skip: "跳过",
  delete: "清理",
  auth: "认证",
  error: "错误",
  system: "系统",
};

const headers = { "Content-Type": "application/json", "X-PhotoJetty": "1" };

function fmtTime(sec: number) {
  return new Date(sec * 1000).toLocaleTimeString("zh-CN", { hour12: false });
}

function fmtDuration(sec: number) {
  if (!Number.isFinite(sec) || sec <= 0) return "<1 秒";
  if (sec < 60) return `${Math.round(sec)} 秒`;
  const m = Math.floor(sec / 60);
  const s = Math.round(sec % 60);
  if (m < 60) return s > 0 ? `${m} 分 ${s} 秒` : `${m} 分`;
  const h = Math.floor(m / 60);
  return `${h} 小时 ${m % 60} 分`;
}

export function RunLogsPanel({
  runId,
  active = false,
  title,
  summary,
  onClear,
  clearing = false,
  refreshKey = 0,
}: {
  runId: string;
  active?: boolean;
  title?: string;
  summary?: RunSummary | null;
  onClear?: () => void;
  clearing?: boolean;
  refreshKey?: number;
}) {
  const [rows, setRows] = useState<LogRow[]>([]);
  const [counts, setCounts] = useState<LogCounts>({
    download: 0,
    skip: 0,
    delete: 0,
    auth: 0,
    error: 0,
    system: 0,
  });
  const [category, setCategory] = useState<string>("all");
  const [query, setQuery] = useState("");
  const [truncated, setTruncated] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const reqIdRef = useRef(0);

  async function load() {
    const reqId = ++reqIdRef.current;
    if (!runId) {
      setRows([]);
      setCounts({ download: 0, skip: 0, delete: 0, auth: 0, error: 0, system: 0 });
      return;
    }
    setLoading(true);
    setError("");
    try {
      const body: Record<string, unknown> = { run_id: runId, limit: 200 };
      if (category !== "all") body.category = category;
      const res = await fetch(import.meta.env.BASE_URL + "api/run-logs", {
        method: "POST",
        headers,
        signal: gatewaySignal,
        body: JSON.stringify(body),
      });
      rejectGatewayAccess(res, "application/json");
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (reqId !== reqIdRef.current) return;
      setRows(data.rows ?? []);
      if (data.counts) setCounts(data.counts);
      setTruncated(Boolean(data.truncated));
    } catch {
      if (reqId !== reqIdRef.current) return;
      setError("无法读取运行明细日志，请刷新重试。");
    } finally {
      if (reqId === reqIdRef.current) setLoading(false);
    }
  }

  useEffect(() => {
    void load();
    if (!active || !runId) return;
    const id = window.setInterval(() => void load(), 2500);
    return () => window.clearInterval(id);
  }, [runId, category, active, refreshKey]);

  async function exportLogs(format: "text" | "jsonl") {
    if (!runId) return;
    try {
      const res = await fetch(import.meta.env.BASE_URL + "api/run-logs-export", {
        method: "POST",
        headers,
        signal: gatewaySignal,
        body: JSON.stringify({ run_id: runId, format }),
      });
      rejectGatewayAccess(res, format === "jsonl" ? "application/x-ndjson" : "text/plain");
      if (!res.ok) throw new Error();
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `photojetty-${runId}.${format === "jsonl" ? "jsonl" : "txt"}`;
      a.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      setError("导出日志失败。");
    }
  }

  const total =
    counts.download +
    counts.skip +
    counts.delete +
    counts.auth +
    counts.error +
    counts.system;

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return rows;
    return rows.filter((r) => r.message.toLowerCase().includes(q));
  }, [rows, query]);

  return (
    <div className="log-panel">
      <div className="log-header">
        <div className="log-title">
          <Terminal size={16} />
          <strong>{title ?? (runId ? `明细日志 · ${runId.slice(0, 8)}` : "明细日志")}</strong>
          {truncated && <span className="pill warn">已达上限</span>}
        </div>
        <div className="log-actions">
          <button
            type="button"
            className="btn-ghost btn-sm"
            onClick={() => void load()}
            disabled={loading || !runId}
          >
            <RefreshCw size={13} /> 刷新
          </button>
          <button
            type="button"
            className="btn-ghost btn-sm"
            disabled={!runId || total === 0}
            onClick={() => void exportLogs("text")}
          >
            <Download size={13} /> .txt
          </button>
          <button
            type="button"
            className="btn-ghost btn-sm"
            disabled={!runId || total === 0}
            onClick={() => void exportLogs("jsonl")}
          >
            <Download size={13} /> .jsonl
          </button>
          {onClear && (
            <button
              type="button"
              className="btn-ghost btn-sm log-clear-btn"
              disabled={clearing || active}
              onClick={onClear}
            >
              <Trash2 size={13} /> 清空日志
            </button>
          )}
        </div>
      </div>

      {summary && (
        <div className={`coverage-bar scope-${summary.scope}`}>
          <div className="coverage-scope">
            <span
              className={`pill ${
                summary.scope === "full" || summary.scope === "baseline"
                  ? "ok"
                  : summary.scope === "partial"
                    ? "warn"
                    : "bad"
              }`}
            >
              {summary.scope_label}
            </span>
            {!!summary.conflicts?.length && <details>
              <summary>已保留原件 · {summary.conflicts.length} 项待核对</summary>
              <ul>{summary.conflicts.map((c,i) => <li key={i}>{c.path}：{c.reason === "size"
                ? `应有 ${c.expected} 字节，实际 ${c.actual} 字节` : "XMP 未能确认写入"}。本次未清理。</li>)}</ul>
            </details>}
            {summary.cleanup_notice && (
              <p className="coverage-cleanup-notice"><strong>清理未完成：</strong>{summary.cleanup_notice}</p>
            )}
            {summary.scope_reasons.length > 0 && (
              <div className="coverage-reasons">
                {summary.scope_reasons.map((reason, idx) => (
                  <span key={idx} className="coverage-reason-chip">{reason}</span>
                ))}
              </div>
            )}
          </div>
          <div className="coverage-metrics">
            {summary.cloud_total !== null && (
              <div className="coverage-metric">
                <span>范围内云端</span>
                <strong>{summary.cloud_total}</strong>
              </div>
            )}
            {summary.scope === "baseline" ? (
              <div className="coverage-metric">
                <span>已绑定文件</span>
                <strong className="tone-ok">{summary.rebuilt_bound ?? 0}</strong>
              </div>
            ) : (
              <>
                <div className="coverage-metric">
                  <span>新下载</span>
                  <strong className="tone-ok">
                    {summary.downloaded}
                    {summary.files_downloaded != null && summary.files_downloaded > summary.downloaded
                      ? ` (${summary.files_downloaded} 文件)`
                      : ""}
                  </strong>
                </div>
                {!!summary.pending_import && <div className="coverage-metric"><span>已有资产待核验</span><strong>{summary.pending_import}</strong></div>}
                {(summary.failed_assets ?? 0) > 0 && (
                  <div className="coverage-metric">
                    <span>失败资产</span>
                    <strong className="tone-bad">{summary.failed_assets}</strong>
                  </div>
                )}
                <div className="coverage-metric">
                  <span>已跳过</span>
                  <strong>{summary.skipped}</strong>
                </div>
              </>
            )}
            {!!summary.quarantined && <div className="coverage-metric"><span>已隔离文件</span><strong>{summary.quarantined}</strong></div>}
            {!!summary.cleanup_held && <div className="coverage-metric"><span>清理待核对</span><strong>{summary.cleanup_held}</strong></div>}
            {summary.deleted > 0 && (
              <div className="coverage-metric">
                <span>已清理</span>
                <strong>{summary.deleted}</strong>
              </div>
            )}
            <button
              type="button"
              className={`coverage-metric coverage-metric-btn ${summary.errors > 0 ? "has-error" : ""}`}
              disabled={summary.errors === 0}
              onClick={() => setCategory("error")}
              title={summary.errors > 0 ? "筛选错误明细" : undefined}
            >
              <span>错误</span>
              <strong className={summary.errors > 0 ? "tone-bad" : ""}>{summary.errors}</strong>
            </button>
            <div className="coverage-metric">
              <span>耗时</span>
              <strong>{fmtDuration(summary.duration_sec)}</strong>
            </div>
          </div>
        </div>
      )}

      <div className="log-toolbar">
        <div className="log-pills" role="tablist" aria-label="日志分类">
          {(["all", "download", "skip", "delete", "auth", "error", "system"] as const).map(
            (cat) => {
              const count = cat === "all" ? total : counts[cat];
              return (
                <button
                  key={cat}
                  type="button"
                  role="tab"
                  aria-selected={category === cat}
                  className={`log-pill cat-${cat} ${category === cat ? "active" : ""}`}
                  onClick={() => setCategory(cat)}
                >
                  {CAT_LABELS[cat]} <em>{count}</em>
                </button>
              );
            },
          )}
        </div>
        <div className="log-search">
          <Search size={14} />
          <input
            type="search"
            placeholder="搜索文件名、错误…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
      </div>

      {error && <p className="inline-error">{error}</p>}

      <div className="log-console" role="log" aria-live="polite">
        {!runId ? (
          <div className="log-empty">请从左侧选择一条运行记录查看明细日志</div>
        ) : filtered.length === 0 ? (
          <div className="log-empty">
            {loading
              ? "正在读取明细日志…"
              : total === 0
                ? "本次运行暂无明细日志（0.4.0 之前的旧运行仅保留汇总结果；或已被清空）"
                : "当前筛选条件下没有匹配日志"}
          </div>
        ) : (
          filtered.map((row) => (
            <div key={row.seq} className={`log-line level-${row.level}`}>
              <span className="log-ts">{fmtTime(row.at)}</span>
              <span className={`log-tag tag-${row.category}`}>
                {CAT_LABELS[row.category] ?? row.category}
              </span>
              <span className="log-msg">{row.message}</span>
            </div>
          ))
        )}
      </div>
    </div>
  );
}
