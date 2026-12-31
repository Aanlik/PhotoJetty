import { useEffect, useRef, useState } from "react";
import { Clock } from "lucide-react";

type Retention = {
  log_retention_days: number;
  notice_retention_days: number;
};

export function RetentionCard({
  initial,
  api,
  disabled = false,
  onSaved,
}: {
  initial?: Retention;
  api: (op: string, data?: object) => Promise<any>;
  disabled?: boolean;
  onSaved?: (saved: Retention) => void;
}) {
  const [logDays, setLogDays] = useState<string>(String(initial?.log_retention_days ?? 30));
  const [noticeDays, setNoticeDays] = useState<string>(String(initial?.notice_retention_days ?? 30));
  const baseline = useRef<Retention | undefined>(undefined);
  const [needsReload, setNeedsReload] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");

  useEffect(() => {
    if (initial && !baseline.current) {
      setLogDays(String(initial.log_retention_days));
      setNoticeDays(String(initial.notice_retention_days));
    }
  }, [initial?.log_retention_days, initial?.notice_retention_days]);

  function beginEdit() {
    baseline.current ??= initial;
    setMsg("");
    setErr("");
  }

  async function reload() {
    setBusy(true);
    try {
      const current: Retention = await api("retention-read", {});
      setLogDays(String(current.log_retention_days));
      setNoticeDays(String(current.notice_retention_days));
      baseline.current = undefined;
      onSaved?.(current);
      setNeedsReload(false);
      setErr("");
    } catch {
      setErr("无法读取最新设置，请重试。");
    } finally { setBusy(false); }
  }

  async function save() {
    const expected = baseline.current ?? initial;
    if (!expected || needsReload) return;
    const logTrim = logDays.trim();
    const noticeTrim = noticeDays.trim();
    const logNum = Number(logTrim);
    const noticeNum = Number(noticeTrim);
    if (
      !/^\d+$/.test(logTrim) ||
      !/^\d+$/.test(noticeTrim) ||
      !Number.isInteger(logNum) ||
      logNum < 1 ||
      logNum > 365 ||
      !Number.isInteger(noticeNum) ||
      noticeNum < 1 ||
      noticeNum > 365
    ) {
      setMsg("");
      setErr("保留天数需为 1–365 之间的整数。");
      return;
    }
    setBusy(true);
    setErr("");
    setMsg("");
    try {
      const res = await api("retention-save", {
        expected,
        settings: { log_retention_days: logNum, notice_retention_days: noticeNum },
      });

      const saved: Retention = {
        log_retention_days: res.log_retention_days,
        notice_retention_days: res.notice_retention_days,
      };
      baseline.current = undefined;
      setLogDays(String(saved.log_retention_days));
      setNoticeDays(String(saved.notice_retention_days));
      const failed = new Set<string>(res.cleanup_failed ?? []);
      const groups = [
        ["logs", "运行明细", res.logs_deleted],
        ["events", "运行事件", res.events_deleted],
        ["conflicts", "冲突历史", res.conflicts_deleted],
        ["notices", "邮件通知", res.notices_deleted],
      ] as const;
      const counts = groups.filter(([key]) => !failed.has(key))
        .map(([, label, count]) => `${label} ${count ?? 0} 条`).join("、");
      setMsg(`已保存（日志 ${saved.log_retention_days} 天 / 通知 ${saved.notice_retention_days} 天）。` +
        (counts ? `本次已清理：${counts}。` : ""));
      if (failed.size) {
        setErr(`${groups.filter(([key]) => failed.has(key)).map(([, label]) => label).join("、")}未能完成清理。可再次点击「保存并立即清理过期记录」重试。`);
      }
      onSaved?.(saved);
    } catch (e) {
      const message = e instanceof Error ? e.message : "";
      if (message.startsWith("保留设置已变化")) setNeedsReload(true);
      setErr(message || "保存保留策略失败，请稍后重试。");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card configuration-retention">
      <div className="card-head">
        <div>
          <h2 className="row" style={{ gap: 7 }}>
            <Clock size={17} /> 日志与通知保留周期
          </h2>
          <p className="hint" style={{ margin: "4px 0 0" }}>
            任务结束时清理过期的运行日志、事件和已结束的冲突日志。每 30 分钟巡检或保存设置时，还会一并清理过期的邮件通知记录。待处理项继续保留。运行历史和明细各保留最近 100 次运行，明细总计最多 10,000 行。达到容量上限时，未到期的旧记录也会清理。
          </p>
        </div>
      </div>
      <div className="adv-grid-2">
        <label>
          运行日志与事件保留天数（1–365）
          <input
            type="number"
            min={1}
            max={365}
            disabled={busy || disabled || !initial || needsReload}
            value={logDays}
            onChange={(e) => {
              setLogDays(e.target.value);
              beginEdit();
            }}
          />
        </label>
        <label>
          邮件通知记录保留天数（1–365）
          <input
            type="number"
            min={1}
            max={365}
            disabled={busy || disabled || !initial || needsReload}
            value={noticeDays}
            onChange={(e) => {
              setNoticeDays(e.target.value);
              beginEdit();
            }}
          />
        </label>
      </div>
      <div className="btn-group" style={{ marginTop: 12 }}>
        <button type="button" disabled={busy || disabled || !initial || needsReload} onClick={() => void save()}>
          保存并立即清理过期记录
        </button>
        {needsReload && <button type="button" className="btn-ghost" disabled={busy} onClick={() => void reload()}>重新读取设置</button>}
      </div>
      {msg && <p role="status" className="status-note ok" style={{ marginTop: 10 }}>{msg}</p>}
      {err && <p role="alert" className="inline-error" style={{ marginTop: 10 }}>{err}</p>}
    </section>
  );
}
