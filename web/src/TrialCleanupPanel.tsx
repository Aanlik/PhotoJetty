import { useConfirm } from "./ConfirmDialog";
import { useState } from "react";
import { FolderSearch, Trash2 } from "lucide-react";
import { RunLogsPanel } from "./RunLogsPanel";

type TrialItem = {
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

  async function scan() {
    setBusy(true);
    setErr("");
    setMsg("");
    try {
      const res = await api("trial-cleanup-preview", {});
      const list: TrialItem[] = res.items ?? [];
      setItems(list);
      setSelected({});
      setMsg(list.length ? `扫描到 ${list.length} 个已校验的试备份目录` : "当前没有可清理的试备份目录");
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
        items: chosen.map((i) => ({ root: i.root_id ?? "default", name: i.name })),
      });
      setMsg(
        `已清理 ${res.removed?.length ?? 0} 个目录，删除 ${res.freed_files ?? 0} 个文件，释放 ${fmtBytes(res.freed_bytes ?? 0)}`,
      );
      if (res.log_run_id) setLogRunId(res.log_run_id);
      const removedSet = new Set(
        (res.removed ?? []).map((r: { root_id?: string; name: string }) => `${r.root_id ?? "default"}:${r.name}`),
      );
      setItems((prev) => (prev ?? []).filter((i) => !removedSet.has(itemKey(i))));
      setSelected({});
      try {
        const next = await api("trial-cleanup-preview", {});
        setItems(next.items ?? []);
      } catch {
        // Keep locally filtered list if post-cleanup rescan fails transiently.
      }
    } catch {
      setErr("清理失败（请确认没有正在运行的任务）。");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card">
      <div className="card-head">
        <div>
          <h2>试备份目录管理与安全清理</h2>
          <p className="hint">
            仅扫描并清理带有有效归属标记 <code>.owner</code> 的 <code>trial-*</code> 临时目录，绝对不会列出或删除正式备份目录。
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

      {msg && <p className="status-note ok">{msg}</p>}
      {err && <p className="inline-error">{err}</p>}

      {items && items.length > 0 && (
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th style={{ width: 38 }}>
                  <input
                    type="checkbox"
                    checked={chosen.length === items.length && items.length > 0}
                    onChange={(e) => {
                      const next: Record<string, boolean> = {};
                      if (e.target.checked) items.forEach((i) => (next[itemKey(i)] = true));
                      setSelected(next);
                    }}
                  />
                </th>
                <th>所属根目录</th>
                <th>目录名称</th>
                <th>文件数</th>
                <th>占用空间</th>
                <th>最后修改时间</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => {
                const key = itemKey(item);
                return (
                  <tr key={key}>
                    <td>
                      <input
                        type="checkbox"
                        checked={Boolean(selected[key])}
                        onChange={(e) =>
                          setSelected((prev) => ({ ...prev, [key]: e.target.checked }))
                        }
                      />
                    </td>
                    <td>{item.root_label ?? "默认目录"}</td>
                    <td><code>{item.name}</code></td>
                    <td>{item.file_count}</td>
                    <td>{fmtBytes(item.total_bytes)}</td>
                    <td>{new Date(item.modified_at * 1000).toLocaleString("zh-CN")}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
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
