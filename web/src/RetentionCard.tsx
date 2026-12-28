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
  const dirtyRef = useRef(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");

  useEffect(() => {
    if (initial && !dirtyRef.current) {
      setLogDays(String(initial.log_retention_days));
      setNoticeDays(String(initial.notice_retention_days));
    }
  }, [initial?.log_retention_days, initial?.notice_retention_days]);

  async function save() {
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
        log_retention_days: logNum,
        notice_retention_days: noticeNum,
      });
      dirtyRef.current = false;
      const saved: Retention = {
        log_retention_days: res.log_retention_days,
        notice_retention_days: res.notice_retention_days,
      };
      setLogDays(String(saved.log_retention_days));
      setNoticeDays(String(saved.notice_retention_days));
      setMsg(
        `已保存（日志 ${saved.log_retention_days} 天 / 通知 ${saved.notice_retention_days} 天）。` +
          `本次已清理明细 ${res.logs_deleted ?? 0} 条、事件 ${res.events_deleted ?? 0} 条、通知 ${res.notices_deleted ?? 0} 条。`,
      );
      onSaved?.(saved);
    } catch (e) {
      setErr(e instanceof Error && e.message ? e.message : "保存保留策略失败，请稍后重试。");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card">
      <div className="card-head">
        <div>
          <h2 className="row" style={{ gap: 7 }}>
            <Clock size={17} /> 日志与通知保留周期
          </h2>
          <p className="hint" style={{ margin: "4px 0 0" }}>
            系统将在每次任务结束及后台定期巡检（每 30 分钟）时，自动清理超过设定天数的运行日志、事件、已结束的冲突日志和邮件通知记录。待处理项不受日志保留天数影响。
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
            disabled={busy || disabled}
            value={logDays}
            onChange={(e) => {
              setLogDays(e.target.value);
              dirtyRef.current = true;
              setErr("");
              setMsg("");
            }}
          />
        </label>
        <label>
          邮件通知记录保留天数（1–365）
          <input
            type="number"
            min={1}
            max={365}
            disabled={busy || disabled}
            value={noticeDays}
            onChange={(e) => {
              setNoticeDays(e.target.value);
              dirtyRef.current = true;
              setErr("");
              setMsg("");
            }}
          />
        </label>
      </div>
      <div className="btn-group" style={{ marginTop: 12 }}>
        <button type="button" disabled={busy || disabled} onClick={() => void save()}>
          保存并立即清理过期记录
        </button>
      </div>
      {msg && <p role="status" className="status-note ok" style={{ marginTop: 10 }}>{msg}</p>}
      {err && <p role="alert" className="inline-error" style={{ marginTop: 10 }}>{err}</p>}
    </section>
  );
}
