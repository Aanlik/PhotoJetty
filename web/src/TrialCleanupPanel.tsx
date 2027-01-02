import { useConfirm } from "./ConfirmDialog";
import { useState } from "react";
import { FolderSearch, Trash2 } from "lucide-react";
import { RunLogsPanel } from "./RunLogsPanel";

const LIMIT = 100;

type TrialItem = {
  revision: string;
  name: string;
  file_count: number;
  total_bytes: number;
  modified_at: number;
  root_id?: string;
  root_label?: string;
};

function itemKey(item: TrialItem) {
  return `${item.root_id ?? "default"}:${item.name}`;
}

function fmtBytes(n: number) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

export function TrialCleanupPanel({
  api,
  disabled = false,
}: {
  api: (op: string, data?: object) => Promise<any>;
  disabled?: boolean;
}) {
  const confirm = useConfirm();
  const [items, setItems] = useState<TrialItem[] | null>(null);
  const [selected, setSelected] = useState<Record<string, boolean>>({});
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");
  const [logRunId, setLogRunId] = useState<string>("");

  const [issues, setIssues] = useState<string[]>([]);

  async function scan() {
    setBusy(true);
    setErr("");
    setMsg("");
    setIssues([]);
    setItems(null);
    setSelected({});
    try {
      const res = await api("trial-cleanup-preview", {});
      const list: TrialItem[] = res.items ?? [];
      setItems(list);
      setIssues(res.issues ?? []);
      setMsg(list.length ? `扫描到 ${list.length} 个已校验的试备份目录` : res.issues?.length ? "" : "当前没有可清理的试备份目录");
    } catch {
      setErr("扫描试备份目录失败，请检查存储挂载状态。");
    } finally {
      setBusy(false);
    }
  }

  const chosen = (items ?? []).filter((i) => selected[itemKey(i)]);

  async function clean() {
    if (!chosen.length) return;
    if (!await confirm(`确认删除选中的 ${chosen.length} 个试备份目录（不会触碰正式备份目录）？`, { action: "删除试备份目录", danger: true })) {
      return;
    }
    setBusy(true);
    setErr("");
    setMsg("");
    try {
      const res = await api("trial-cleanup", {
        items: chosen.map((i) => ({ root: i.root_id ?? "default", name: i.name, revision: i.revision })),
      });
      setMsg(res.removed?.length || res.freed_files
        ? `已清理 ${res.removed?.length ?? 0} 个目录，删除 ${res.freed_files ?? 0} 个文件，释放 ${fmtBytes(res.freed_bytes ?? 0)}`
        : "");
      if (res.skipped?.length) {
        const partial = res.partial?.length ?? 0;
        const failed: { root_id: string; count: number }[] = res.failed_roots ?? [];
        const inaccessible = failed.map(({ root_id, count }) => {
          const label = chosen.find((i) => (i.root_id ?? "default") === root_id)?.root_label;
          return `「${label || root_id}」无法访问，跳过 ${count} 个目录。`;
        });
        const untouched = res.skipped.length - partial - failed.reduce((n, r) => n + r.count, 0);
        setErr([
          `有 ${res.skipped.length} 个目录未完成清理。`,
          partial ? `其中 ${partial} 个目录已删除文件，仍需核对。` : "",
          ...inaccessible,
          partial && untouched > 0 ? `另有 ${untouched} 个目录未删除文件。` : "",
          failed.length ? "请检查挂载和授权后重新扫描。" : "请核对剩余文件和存储权限后重试。",
        ].join(""));
      }
      if (res.log_run_id) setLogRunId(res.log_run_id);
      const removedSet = new Set(
        (res.removed ?? []).map((r: { root_id?: string; name: string }) => `${r.root_id ?? "default"}:${r.name}`),
      );
      setItems((prev) => (prev ?? []).filter((i) => !removedSet.has(itemKey(i))));
      setSelected({});
      try {
        const next = await api("trial-cleanup-preview", {});
        setItems(next.items ?? []);
        setIssues(next.issues ?? []);
      } catch {
        setItems(null);
        setIssues(["清理后无法刷新目录，请重新扫描。"]);
      }
    } catch {
      setErr("未能确认清理结果，请检查运行中的任务并重新扫描。");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card configuration-trial">
      <div className="card-head">
        <div>
          <h2>试备份目录</h2>
          <p className="hint">
            仅列出 PhotoJetty 已核对归属的 <code>trial-*</code> 临时目录。每次最多清理 100 个目录。扫描后内容有变化的目录将跳过。
          </p>
        </div>
        <div className="btn-group">
          <button type="button" className="btn-ghost" onClick={() => void scan()} disabled={busy || disabled}>
            <FolderSearch size={15} /> 扫描试备份目录
          </button>
          {chosen.length > 0 && (
            <button type="button" className="btn-danger" onClick={() => void clean()} disabled={busy || disabled}>
              <Trash2 size={15} /> 清理所选（{chosen.length}）
            </button>
          )}
        </div>
      </div>

      {msg && <p className="status-note ok" role="status">{msg}</p>}
      {issues.map((issue, index) => (
        <p className="inline-error" role="alert" key={index}>{issue}</p>
      ))}
      {err && <p className="inline-error" role="alert">{err}</p>}

      {items && items.length > 0 && (
        <div className="trial-directory-results">
          <label className="trial-select-all">
            <input
              type="checkbox"
              disabled={busy || disabled}
              checked={items.slice(0, LIMIT).every((i) => selected[itemKey(i)])}
              onChange={(e) => {
                const next: Record<string, boolean> = {};
                if (e.target.checked) items.slice(0, LIMIT).forEach((i) => (next[itemKey(i)] = true));
                setSelected(next);
              }}
            />
            {items.length > LIMIT ? "选择前 100 个目录" : "全选试备份目录"}
          </label>
          <ul aria-label="可清理的试备份目录" className="trial-directory-list">
            {items.map((item) => {
              const key = itemKey(item);
              return (
                <li className="trial-directory" key={key}>
                  <label className="trial-directory-name">
                    <input
                      type="checkbox"
                      disabled={busy || disabled || (!selected[key] && chosen.length >= LIMIT)}
                      checked={Boolean(selected[key])}
                      onChange={(e) =>
                        setSelected((prev) => ({ ...prev, [key]: e.target.checked }))
                      }
                    />
                    <span>
                      <code>{item.name}</code>
                      <small>{item.root_label ?? "默认目录"}</small>
                    </span>
                  </label>
                  <dl className="trial-directory-meta">
                    <div><dt>文件数</dt><dd>{item.file_count}</dd></div>
                    <div><dt>占用空间</dt><dd>{fmtBytes(item.total_bytes)}</dd></div>
                    <div><dt>最后修改时间</dt><dd>{new Date(item.modified_at * 1000).toLocaleString("zh-CN")}</dd></div>
                  </dl>
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {logRunId && (
        <div style={{ marginTop: 14 }}>
          <RunLogsPanel runId={logRunId} title="本次清理操作明细日志" />
        </div>
      )}
    </section>
  );
}
