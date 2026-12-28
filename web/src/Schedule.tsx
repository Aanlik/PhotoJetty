export type Rule =
  | { mode: "manual" }
  | { mode: "interval"; hours: string }
  | { mode: "fixed"; time: string; timezone: string };
export type Plan = {
  rule: Rule;
  timezone: string;
  auth: "paused" | "unverified" | "verified";
  pending: boolean;
  sync_required?: boolean;
  manual_paused?: boolean;
  manual_paused_since?: number | null;
  pending_status?: "reserved" | "running" | "reconciling" | "unknown" | null;
  next: string | null;
  overdue: boolean;
};
export function ScheduleFields({
  rule,
  change,
}: {
  rule: Rule;
  change: (rule: Rule) => void;
}) {
  return (
    <>
      <label>
        运行计划
        <select
          value={rule.mode}
          onChange={(e) =>
            change(
              e.target.value === "fixed"
                ? { mode: "fixed", time: "07:30", timezone: "Asia/Shanghai" }
                : e.target.value === "interval"
                  ? { mode: "interval", hours: "6" }
                  : { mode: "manual" },
            )
          }
        >
          <option value="manual">仅手动</option>
          <option value="fixed">每天固定时刻</option>
          <option value="interval">每隔 N 小时</option>
        </select>
      </label>
      {rule.mode === "fixed" && (
        <>
          <label>
            每天运行时刻
            <input
              type="time"
              required
              value={rule.time}
              onChange={(e) => change({ ...rule, time: e.target.value })}
            />
          </label>
          <label>
            时区（IANA）
            <input
              required
              list="zones"
              value={rule.timezone}
              onChange={(e) => change({ ...rule, timezone: e.target.value })}
            />
          </label>
          <datalist id="zones">
            {[
              "Asia/Shanghai",
              "Asia/Tokyo",
              "America/New_York",
              "Europe/London",
              "UTC",
            ].map((z) => (
              <option key={z} value={z} />
            ))}
          </datalist>
        </>
      )}
      {rule.mode === "interval" && (
        <label>
          间隔小时数（正整数）
          <input
            required
            inputMode="numeric"
            pattern="[1-9][0-9]*"
            value={rule.hours}
            onChange={(e) => change({ ...rule, hours: e.target.value })}
          />
        </label>
      )}
    </>
  );
}
export function PlanSummary({ plan, enabled }: { plan: Plan; enabled: boolean }) {
  const r = plan.rule;
  return (
    <div aria-live="polite" style={{ overflowWrap: "anywhere" }}>
      <h2>
        {r.mode === "manual"
          ? "仅手动"
          : r.mode === "fixed"
            ? "每天 " + r.time
            : "每隔 " + r.hours + " 小时"}
      </h2>
      {plan.sync_required ? (
        <p role="alert">配置已保存，运行计划尚未同步。</p>
      ) : plan.pending ? (
        <p>
          {plan.pending_status === "running"
            ? "计划备份正在运行。"
            : plan.pending_status === "reserved"
              ? "计划已领取，正在等待启动确认。"
              : plan.pending_status === "reconciling"
                ? "计划备份已结束，等待核对运行记录。"
                : "上次计划备份结果不明，现有记录不足以确认是否完成。"}
          核对前不会再次派发，也不能修改此任务。
        </p>
      ) : (
        plan.next && (
          <>
            {plan.overdue ? "原计划已到期" : "下次计划时间"} · {plan.timezone}
            <code>{plan.next}</code>
          </>
        )
      )}
      {plan.manual_paused ? (
        <p role="status">运行计划已手动暂停，恢复后按新周期运行（不补跑）。</p>
      ) : plan.auth === "paused" ? (
        <p>认证已暂停，请重新验证账号。恢复后不补跑。</p>
      ) : (
        plan.auth === "unverified" && <p>账号尚未验证</p>
      )}
      {r.mode !== "manual" && (!enabled ? <p>全局自动派发已关闭，计划时间仅供预览。</p> : !plan.manual_paused && <p>全局自动派发已启用。</p>)}
    </div>
  );
}
