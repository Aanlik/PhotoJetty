import { useConfirm } from "./ConfirmDialog";
import { NoticeNotFound } from "./apiErrors";
import { useEffect, useRef, useState } from "react";
import { Mail, RotateCw, Trash2, TriangleAlert } from "lucide-react";

type Status = "sent" | "sending" | "failed" | "unknown" | "local" | "skipped";
type RecordRow = {
  id: number;
  kind:
    "recovered" | "cleanup_hold" | "incomplete" | "stream_exhausted" | "deadline" | "storage" | "renew" | "expired" | "test";
  delivery: Status;
  occurred: number;
  resolved: boolean;
  can_resend: boolean;
};
type Target = { id: string; version: string };
export type Detail = RecordRow & {
  action?: "events" | "storage";
  runId?: string;
  target?: Target | null;
  targets?: Target[];
  source?: string;
  reason?: string;
  firstTask?: string;
  attempts: {
    mode: "initial" | "retry" | "manual";
    at: number;
    outcome: Status;
  }[];
};
type Review = { nonce: string; warning: string };
const status = {
  sent: "中继已接受",
  sending: "提交中",
  failed: "提交失败",
  unknown: "投递不明",
  local: "仅站内",
  skipped: "已跳过",
};
const kind = {
  test: "本地投递测试",
  recovered: "备份已恢复",
  cleanup_hold: "旧任务已暂停",
  incomplete: "备份未完整完成",
  storage: "严重存储异常",
  stream_exhausted: "引擎流传输重试耗尽",
  deadline: "引擎运行超时",
  renew: "会话建议续验",
  expired: "账号需要重新验证",
};
const mode = {
  initial: "首次提交",
  retry: "失败重试",
  manual: "管理员人工重发",
};
const stamp = (seconds: number) =>
  new Date(seconds * 1000).toLocaleString("zh-CN", { hour12: false });

export function Notices({
  api,
  openTarget,
  taskLabel,
  blocked,
  openAlert,
  initialId,
  onOpenSmtp,
}: {
  initialId?: number;
  openAlert: (detail: Detail) => void;
  openTarget: (target: Target, task: boolean, active: () => boolean, detail: Detail) => Promise<boolean>;
  taskLabel: (id: string) => string | undefined;
  blocked: boolean;
  api: (op: string, data: object) => Promise<any>;
  onOpenSmtp?: () => void;
}) {
  const confirm = useConfirm();
  const [rows, setRows] = useState<RecordRow[]>([]);
  const [query, setQuery] = useState("");
  const panel = useRef<HTMLElement>(null);
  // undefined: paginated list; null: lookup without a result.
  const [found, setFound] = useState<RecordRow | null>();
  const [enabled, setEnabled] = useState<boolean>();
  const visibleRows = rows;
  const displayed = found === undefined ? visibleRows : found ? [found] : [];
  const [more, setMore] = useState(false);
  const [busy, setBusy] = useState(true);
  const [detail, show] = useState<Detail>();
  const [review, ask] = useState<Review>();
  const [pending, setPending] = useState<Record<number, string>>({});
  const [unconfirmed, setUnconfirmed] = useState<number>();
  const [error, warn] = useState("");
  const [noticeMsg, setNoticeMsg] = useState("");
  const dialog = useRef<HTMLDialogElement>(null);
  async function load(before?: number) {
    const page = await api("notice-list", { before });
    setEnabled(page.enabled);
    setRows((old) => (before ? [...old, ...page.rows] : page.rows));
    setMore(page.more);
  }
  async function perform(
    action: () => Promise<unknown>,
    failure = "操作未完成，请刷新发送记录核对状态。",
  ) {
    setBusy(true);
    warn("");
    setNoticeMsg("");
    setUnconfirmed(undefined);
    try {
      await action();
    } catch (e) {
      warn(e instanceof NoticeNotFound ? "未找到这条通知，请核对编号。" : failure);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    void perform(async () => {
      await load();
      if (initialId) {
        setQuery("#" + initialId);
        await find(initialId);
        panel.current?.scrollIntoView({ block: "start" });
      }
    });
  }, [initialId]);
  useEffect(() => {
    if (review) dialog.current?.showModal();
  }, [review]);
  function backToList() {
    setFound(undefined);
    setQuery("");
    show(undefined);
    warn("");
    setNoticeMsg("");
  }
  function lookup() {
    if (busy) return;
    const value = query.trim().replace(/^#/, "");
    const id = Number(value);
    show(undefined);
    setFound(null);
    setNoticeMsg("");
    if (!/^[1-9]\d*$/.test(value) || !Number.isSafeInteger(id)) {
      warn("请输入有效的通知编号，例如 #12。");
      return;
    }
    void perform(() => find(id));
  }
  async function find(id: number) {
    try {
      setFound(await inspect(id));
    } catch (e) {
      setFound(null);
      warn(
        e instanceof NoticeNotFound
          ? "未找到这条通知，请核对编号。"
          : "无法读取通知，请检查连接后重试。",
      );
    }
  }
  function refresh() {
    if (found !== undefined) return lookup();
    show(undefined);
    void perform(() => load());
  }
  async function clearAll() {
    if (busy) return;
    if (!await confirm("清空所有已完结的通知记录？（发送中和未关闭的告警会保留）", { action: "清空通知记录", danger: true })) return;
    void perform(async () => {
      const res = await api("notice-clear", {});
      setPending({});
      ask(undefined);
      setFound(undefined);
      show(undefined);
      setQuery("");
      setNoticeMsg(`已清理 ${res?.cleared ?? 0} 条已完结通知记录。`);
      try {
        await load();
      } catch {
        warn("已完成清理，但刷新通知列表失败，请点击「刷新」核对。");
      }
    }, "清空通知记录失败，请稍后重试。");
  }
  async function inspect(id: number) {
    const next: Detail = await api("notice-detail", { id });
    show(next);
    setFound((old) => (old?.id === id ? next : old));
    setPending((old) => {
      const remaining = { ...old };
      delete remaining[id];
      return remaining;
    });
    setRows((old) => old.map((r) => (r.id === id ? next : r)));
    return next;
  }
  function accountLink(target: Target, task = false) {
    return (
      <button
        className={task ? "light" : ""}
        disabled={busy || blocked}
        onClick={() => {
          if (!detail || busy) return;
          void perform(async () => {
            const latest = await inspect(detail.id);
            const next = task
              ? latest.targets?.find((item) => item.id === target.id)
              : latest.target;
            if (latest.resolved || !next) {
              warn(task ? "此任务已不再关联这条通知。" : "这条通知已没有可用的关联账号。");
              return;
            }
            const active = () => !!panel.current;
            if (active() && !(await openTarget(next, task, active, latest)))
              warn("任务或账号状态已变更，请刷新通知后重试。");
          }, "无法核对关联账号，请检查连接后重试。");
        }}
      >
        {task ? taskLabel(target.id) || "查看关联任务" : "查看关联账号"}
      </button>
    );
  }
  async function reconcile(id: number, message: string) {
    try {
      const next = await inspect(id);
      if (!next.attempts.some((attempt) => attempt.mode === "manual"))
        setUnconfirmed(id);
    } catch {
      setPending((old) => ({ ...old, [id]: message }));
    }
  }
  async function decide(confirm: boolean) {
    if (!detail || !review || busy) return;
    const id = detail.id;
    await perform(async () => {
      ask(undefined);
      show(undefined);
      const payload = { id, nonce: review.nonce };
      if (!confirm) {
        try {
          await api("notice-cancel", payload);
        } finally {
          await inspect(id);
        }
        return;
      }
      let message: string;
      try {
        const receipt: { delivery: Status } = await api("notice-resend", {
          ...payload,
          confirmed: true,
        });
        message = "已记录人工重发：" + status[receipt.delivery] + "。";
      } catch {
        message = "未收到重发确认。";
      }
      await reconcile(id, message);
    });
  }
  return (
    <section className="notices" ref={panel}>
      <div className="notice-head">
        <div>
          <h2 className="row" style={{ gap: 8 }}>
            <Mail size={19} />
            通知记录
            {enabled !== undefined && (
              <span className={`pill ${enabled ? "ok" : "muted"}`}>
                {enabled ? "已启用" : "未启用"}
              </span>
            )}
          </h2>
          <small style={{ marginTop: 4 }}>
            未启用邮件时，异常仍保留在这里。
          </small>
        </div>
        <div className="btn-group">
          <button type="button" className="btn-ghost btn-sm" disabled={busy} onClick={refresh}>
            <RotateCw size={14} />
            刷新
          </button>
          {enabled === true && visibleRows.some((r) => r.delivery !== "sending") && (
            <button type="button" className="btn-ghost btn-sm log-clear-btn" disabled={busy} onClick={clearAll}>
              <Trash2 size={14} />
              清空记录
            </button>
          )}
        </div>
      </div>
      {noticeMsg && <p role="status" className="status-note ok">{noticeMsg}</p>}
      {enabled === false && !initialId && !rows.length ? (
        <div className="notice-empty">
          <Mail size={26} />
          <strong>邮件通知尚未启用</strong>
          <small>目前没有站内告警。配置 SMTP 后，也可以通过邮件接收提醒。</small>
          {onOpenSmtp && (
            <button type="button" className="btn-sm" onClick={onOpenSmtp}>
              前往配置邮件通知
            </button>
          )}
        </div>
      ) : (
      <>
      <form
        className="notice-lookup"
        role="search"
        onSubmit={(e) => {
          e.preventDefault();
          lookup();
        }}
      >
        <input
          aria-label="通知编号"
          inputMode="numeric"
          placeholder="通知编号，如 #12"
          value={query}
          disabled={busy}
          onChange={(e) => {
            const value = e.target.value;
            setQuery(value);
            warn("");
            setNoticeMsg("");
            show(undefined);
            if (found !== undefined) setFound(value.trim() ? null : undefined);
          }}
        />
        <button disabled={busy || !query.trim()}>查找</button>
      </form>
      {found !== undefined && (
        <button className="light" disabled={busy} onClick={backToList}>
          返回列表
        </button>
      )}
      {error && <p role="alert">{error}</p>}
      {displayed.length === 0 && !error && (
        <small>
          {busy
            ? "正在加载…"
            : found === null
              ? "点击查找或按回车查看通知。"
              : "暂无发送记录"}
        </small>
      )}
      {displayed.map((r) => (
        <div className="notice-item" key={r.id}>
          <button
            className="notice-line"
            disabled={busy || !!pending[r.id]}
            aria-expanded={detail?.id === r.id}
            onClick={() =>
              detail?.id === r.id
                ? show(undefined)
                : perform(() => inspect(r.id), "无法读取通知，请检查连接后重试。")
            }
          >
            <div>
              {r.resolved && "已关闭 · "}{kind[r.kind]}
              <small>
                #{r.id} · {stamp(r.occurred)}
              </small>
            </div>
            <b className={"delivery " + r.delivery}>
              {pending[r.id] ? "待核对" : status[r.delivery]}{" "}
              {!pending[r.id] && (detail?.id === r.id ? "−" : "＋")}
            </b>
          </button>
          {pending[r.id] && (
            <div className="attempts">
              <small role="status">
                {pending[r.id]}暂时无法读取详情，重新读取不会发送邮件。
              </small>
              <button
                className="light"
                disabled={busy}
                onClick={() => perform(() => reconcile(r.id, pending[r.id]))}
              >
                重新读取发送记录
              </button>
            </div>
          )}
          {detail?.id === r.id && (
            <div className="attempts">
              {unconfirmed === r.id && (
                <small role="alert">
                  尚未查到人工重发记录。请先核对收件箱，再决定是否重新确认。
                </small>
              )}
              {detail.source && (
                <strong>
                  {detail.source}
                  {detail.reason && " · " + detail.reason}
                </strong>
              )}
              {detail.firstTask && <small>首次触发：{detail.firstTask}</small>}
              {detail.action && (
                <button className="light" onClick={() => openAlert(detail)}>
                  {detail.action === "storage" ? "检查存储" : "查看运行记录"}
                </button>
              )}
              {detail.target && <div>{accountLink(detail.target)}</div>}
              {!!detail.targets?.length && (
                <div className="related-tasks">
                  <small>当前关联任务</small>
                  {detail.targets.map((t) => (
                    <span key={t.id}>{accountLink(t, true)}</span>
                  ))}
                </div>
              )}
              {detail.attempts.length === 0 && <small>没有邮件提交记录</small>}
              {detail.attempts.map((a, i) => (
                <div className="attempt-row" key={i}>
                  <div>
                    <strong>{mode[a.mode]}</strong>
                    <small>{stamp(a.at)}</small>
                  </div>
                  <span className={`delivery ${a.outcome}`}>{status[a.outcome]}</span>
                </div>
              ))}
              {detail.resolved ? (
                <small>
                  {detail.delivery === "skipped"
                    ? "提交前事件已关闭，本次未发送。"
                    : "事件已关闭"}
                </small>
              ) : detail.can_resend ? (
                <button
                  disabled={busy}
                  onClick={() =>
                    perform(async () =>
                      ask(await api("notice-review", { id: r.id })),
                    )
                  }
                >
                  查看重发确认
                </button>
              ) : (
                detail.delivery === "unknown" && (
                  <small>投递结果不明，不会自动重发。</small>
                )
              )}
            </div>
          )}
        </div>
      ))}
      {found === undefined && more && (
        <button
          disabled={busy}
          className="light btn-sm"
          style={{ marginTop: 10 }}
          onClick={() => perform(() => load(rows[rows.length - 1].id))}
        >
          加载更早记录
        </button>
      )}
      </>
      )}
      {review && detail && (
        <dialog
          aria-labelledby="confirm-title"
          ref={dialog}
          onCancel={(e) => {
            e.preventDefault();
            void decide(false);
          }}
        >
          <TriangleAlert color="#b45309" />
          <h2 id="confirm-title">确认人工重发？</h2>
          <p>
            #{detail.id} · {kind[detail.kind]}
            <br />
            {review.warning}
          </p>
          <div className="notice-head">
            <button
              className="light"
              disabled={busy}
              autoFocus
              onClick={() => decide(false)}
            >
              取消
            </button>
            <button disabled={busy} onClick={() => decide(true)}>
              确认重发一次
            </button>
          </div>
        </dialog>
      )}
    </section>
  );
}
