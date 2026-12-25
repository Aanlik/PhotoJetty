import { gatewaySignal, rejectGatewayAccess } from "./gatewayAccess";
import { useState, useEffect } from "react";
import { Download } from "lucide-react";

type RunOption = {
  task_id?: string;
  account_id: string;
  run_id: string;
  action: string;
  at: number;
};
type Entry = RunOption & { seq: number; code: string; count_text: string };
type Filter = {
  task_id?: string;
  result?: string;
  since?: number;
  until?: number;
  account_id?: string;
  run_id?: string;
};
const action: Record<string, string> = {
  sample: "小批试备份",
  backup: "备份",
  auth: "账号验证",
  dry_run: "远程演练",
  xmp_only: "仅写入 XMP",
  list_names: "列出预计下载文件名",
};
const phases: Record<string, string> = {
  running: "开始运行",
  auth_exited: "认证进程结束",
  session_valid: "会话有效",
  sample_exited: "试备份进程结束",
  backup_exited: "备份进程结束",
  dry_run_exited: "远程演练结束",
  xmp_only_exited: "仅写 XMP 结束",
  list_names_exited: "文件名列表结束",
  stream_exhausted: "引擎流传输重试耗尽",
  engine_nonzero: "引擎异常退出",
  await_code: "等待验证码",
  await_password: "等待密码",
};
const headers = { "Content-Type": "application/json", "X-PhotoJetty": "1" };
const short = (s: string) => s.slice(0, 8);

function midnight(date: string, next = false) {
  if (!date) return undefined;
  const t = new Date(date + "T00:00:00");
  if (next) t.setDate(t.getDate() + 1);
  return t.getTime() / 1000;
}

export function Events({
  stages,
  tasks = {},
  initialRun,
  onSelectRun,
  onClearAll,
}: {
  stages: Record<string, string>;
  tasks?: Record<string, string>;
  initialRun?: string;
  onSelectRun?: (runId: string) => void;
  onClearAll?: () => void;
}) {
  const [catalog, setCatalog] = useState<RunOption[]>([]);
  const [filter, setFilter] = useState<Filter>({ run_id: initialRun });
  const [compact, setCompact] = useState(!!initialRun);
  const [start, begin] = useState(""),
    [end, finish] = useState("");
  function resetFilters(run_id?: string) {
    begin("");
    finish("");
    setFilter({ run_id });
  }
  const taskIds = Array.from(
    new Set([
      ...Object.keys(tasks),
      ...catalog.flatMap((r) => (r.task_id ? [r.task_id] : [])),
    ]),
  );
  const taskRuns = catalog.filter(
    (r) => !filter.task_id || r.task_id === filter.task_id,
  );
  const accounts = Array.from(new Set(taskRuns.map((r) => r.account_id)));
  if (filter.account_id && !accounts.includes(filter.account_id))
    accounts.push(filter.account_id);
  const runs = taskRuns.filter(
    (r) => !filter.account_id || r.account_id === filter.account_id,
  );
  return (
    <section className="events">
      <div className="notice-head">
        <h2>运行事件</h2>
        {compact && (
          <button className="light" onClick={() => setCompact(false)}>
            调整筛选
          </button>
        )}
      </div>
      <div hidden={compact}>
        <div className="filters">
          <label>
            备份任务
            <select
              value={filter.task_id || ""}
              onChange={(e) =>
                setFilter({
                  ...filter,
                  task_id: e.target.value || undefined,
                  account_id: undefined,
                  run_id: undefined,
                })
              }
            >
              <option value="">全部任务</option>
              {taskIds.map((id) => (
                <option key={id} value={id}>
                  {tasks[id] || "任务 · " + short(id)}
                </option>
              ))}
            </select>
          </label>
          <label>
            结束结果
            <select
              value={filter.result || ""}
              onChange={(e) =>
                setFilter({ ...filter, result: e.target.value || undefined })
              }
            >
              <option value="">全部事件</option>
              {Object.entries(stages)
                .filter(
                  ([key]) => !["running", "password", "code"].includes(key),
                )
                .map(([k, v]) => (
                  <option key={k} value={k}>
                    {v}
                  </option>
                ))}
            </select>
          </label>
          <label>
            账号标识
            <select
              value={filter.account_id || ""}
              onChange={(e) =>
                setFilter({
                  ...filter,
                  run_id: undefined,
                  account_id: e.target.value || undefined,
                })
              }
            >
              <option value="">全部账号</option>
              {accounts.map((a) => (
                <option key={a} value={a}>
                  账号 · {short(a)}
                </option>
              ))}
            </select>
          </label>
          <label>
            运行编号
            <select
              value={filter.run_id || ""}
              onChange={(e) =>
                setFilter({ ...filter, run_id: e.target.value || undefined })
              }
            >
              <option value="">全部运行</option>
              {filter.run_id &&
                !runs.some((r) => r.run_id === filter.run_id) && (
                  <option value={filter.run_id}>
                    运行 · {short(filter.run_id)}
                  </option>
                )}
              {runs.map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  {action[r.action]} · {short(r.run_id)}
                </option>
              ))}
            </select>
          </label>
          <label>
            起始日期
            <input
              type="date"
              min="1970-01-02"
              value={start}
              onChange={(e) => {
                begin(e.target.value);
                setFilter({ ...filter, since: midnight(e.target.value) });
              }}
            />
          </label>
          <label>
            结束日期
            <input
              type="date"
              min="1970-01-02"
              value={end}
              onChange={(e) => {
                finish(e.target.value);
                setFilter({ ...filter, until: midnight(e.target.value, true) });
              }}
            />
          </label>
        </div>
        <small>
          按本机日期，含结束日。账号和运行编号取自最近 100 次运行。
          {filter.result ? "仅显示匹配的结束事件。" : ""}
        </small>
        {Object.values(filter).some(Boolean) && (
          <button
            className="light"
            onClick={() => resetFilters()}
          >
            清除筛选
          </button>
        )}
      </div>
      {initialRun && filter.run_id !== initialRun && (
        <div className="run-scope">
          <small role="status">
            {filter.run_id
              ? "当前查看的是其他运行。"
              : "当前筛选未限定告警对应的运行。"}
          </small>
          <button className="light" onClick={() => resetFilters(initialRun)}>
            返回告警运行
          </button>
        </div>
      )}
      {start && end && start > end ? (
        <p role="alert">结束日期不能早于起始日期。</p>
      ) : (
        <Feed
          key={JSON.stringify(filter)}
          filter={filter}
          stages={stages}
          catalog={setCatalog}
          onSelectRun={onSelectRun}
          onClearAll={onClearAll}
        />
      )}
    </section>
  );
}

type EventPage = { rows: Entry[]; older: boolean; catalog?: RunOption[] };

// POST keeps filters out of URLs and preserves the gateway's same-origin checks.
async function streamEvents(
  query: Filter & { after: number },
  signal: AbortSignal,
  receive: (page: EventPage) => void,
  online: () => void,
) {
  const idle = new AbortController();
  let watchdog = 0;
  function reset() {
    clearTimeout(watchdog);
    watchdog = window.setTimeout(() => idle.abort(), 9000);
  }
  reset();
  try {
    const res = await fetch(import.meta.env.BASE_URL + "api/events-stream", {
      method: "POST",
      headers,
      body: JSON.stringify(query),
      signal: AbortSignal.any([gatewaySignal, signal, idle.signal]),
    });
    rejectGatewayAccess(res, "text/event-stream");
    if (res.status === 401 || res.status === 403) return false;
    if (
      !res.ok ||
      !res.body ||
      !res.headers.get("content-type")?.startsWith("text/event-stream")
    )
      throw Error();
    const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
    let pending = "";
    while (!signal.aborted) {
      const { done, value } = await reader.read();
      if (done) throw Error();
      pending += value;
      const frames = pending.split("\n\n");
      pending = frames.pop()!;
      for (const frame of frames) {
        if (signal.aborted) return false;
        if (frame.startsWith("event: end\n")) return true;
        if (!frame.startsWith(":")) {
          const line = frame.split("\n").find((s) => s.startsWith("data: "));
          if (!line) throw Error();
          receive(JSON.parse(line.slice(6)));
        }
        reset();
        online();
      }
    }
    return false;
  } finally {
    clearTimeout(watchdog);
    idle.abort();
  }
}

function Feed({
  filter,
  stages,
  catalog,
  onSelectRun,
  onClearAll,
}: {
  filter: Filter;
  stages: Record<string, string>;
  catalog: (v: RunOption[]) => void;
  onSelectRun?: (runId: string) => void;
  onClearAll?: () => void;
}) {
  const [rows, setRows] = useState<Entry[]>([]);
  const [status, setStatus] = useState("连接中");
  const [busy, wait] = useState(false);
  const [error, setError] = useState("");
  const [visible, show] = useState(50);
  const [older, more] = useState(false);
  const [before, jump] = useState<number>();
  const [snapshot, freeze] = useState<number>();
  useEffect(() => {
    setRows([]);
    more(false);
    show(50);
    setStatus("连接中");
    let rowsInWindow = 0,
      after = 0,
      closed = false,
      timer = 0;
    const controller = new AbortController();
    let failures = 0;
    function receive(data: EventPage) {
      if (data.catalog) catalog(data.catalog);
      const batch: Entry[] = data.rows.filter((r: Entry) => r.seq > after);
      if (data.older || batch.length + rowsInWindow > 200) more(true);
      rowsInWindow = Math.min(200, rowsInWindow + batch.length);
      if (batch.length) {
        after = batch[batch.length - 1].seq;
        setRows((old) => [...batch.slice().reverse(), ...old].slice(0, 200));
      }
    }
    function denied() {
      setRows([]);
      catalog([]);
      setStatus("请重新登录");
    }
    async function connect(): Promise<void> {
      try {
        const ended = await streamEvents(
          { ...filter, after },
          controller.signal,
          receive,
          () => setStatus("实时连接"),
        );
        if (closed) return;
        if (!ended) return denied();
        failures = 0;
        timer = window.setTimeout(connect, 0);
      } catch {
        if (closed) return;
        if (++failures >= 2) {
          setStatus("实时连接中断 · 切换到短轮询");
          return poll();
        }
        setStatus("实时连接中断 · 正在重连");
        timer = window.setTimeout(connect, 1000);
      }
    }
    async function poll(): Promise<void> {
      let delay = 2000;
      try {
        const response = await fetch(import.meta.env.BASE_URL + "api/events", {
          method: "POST",
          headers,
          body: JSON.stringify({
            ...filter,
            after,
            ...(after === 0 ? { latest: true, limit: 200, before } : {}),
          }),
          signal: AbortSignal.any([
            gatewaySignal,
            controller.signal,
            AbortSignal.timeout(10000),
          ]),
        });
        if (closed) return;
        rejectGatewayAccess(response, "application/json");
        if (response.status === 401 || response.status === 403) return denied();
        if (!response.ok) throw Error();
        const data = await response.json();
        if (closed) return;
        receive(data);
        if (before) {
          setStatus("历史页 · 暂停刷新");
          return;
        }
        if (failures < 2) {
          setStatus("正在连接实时日志");
          return connect();
        }
        delay = data.rows.length === 100 ? 0 : 2000;
        setStatus(delay ? "已连接 · 短轮询每 2 秒刷新" : "正在补齐记录");
      } catch {
        if (closed) return;
        setStatus("连接中断 · 自动重试");
      }
      if (!closed) timer = window.setTimeout(poll, delay);
    }
    poll();
    return () => {
      closed = true;
      controller.abort();
      clearTimeout(timer);
    };
  }, [filter, catalog, before]);
  async function download() {
    wait(true);
    setError("");
    try {
      const response = await fetch(
        import.meta.env.BASE_URL + "api/events-export",
        {
          method: "POST",
          headers,
          signal: gatewaySignal,
          body: JSON.stringify({ ...filter, through: snapshot ?? rows[0].seq }),
        },
      );
      rejectGatewayAccess(response, "application/x-ndjson");
      if (!response.ok || gatewaySignal.aborted) throw Error();
      const blob = await response.blob();
      if (gatewaySignal.aborted) return;
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "photojetty.jsonl";
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      setError("导出失败，请检查连接后重试。");
    } finally {
      wait(false);
    }
  }
  return (
    <>
      <div className="feedbar">
        <small role="status">
          {status} · {rows.length} 条
        </small>
        <div className="btn-group">
          <button disabled={!rows.length || busy} onClick={download}>
            <Download size={15} />
            脱敏导出
          </button>
          {onClearAll && (
            <button
              type="button"
              className="btn-ghost log-clear-btn"
              disabled={!rows.length || busy}
              onClick={onClearAll}
            >
              清空事件
            </button>
          )}
        </div>
      </div>
      {before && (
        <button
          className="light"
          onClick={() => {
            jump(undefined);
            freeze(undefined);
          }}
        >
          返回最新事件
        </button>
      )}
      {(older || before) && (
        <small>每页最多 200 条，导出包含本次筛选快照的全部记录。</small>
      )}
      {error && <p role="alert">{error}</p>}
      {!rows.length &&
        (status.startsWith("已连接") || status === "实时连接") && (
          <p>没有符合条件的事件</p>
        )}
      {rows.slice(0, visible).map((r) => (
        <article
          data-seq={r.seq}
          key={r.seq}
          className={onSelectRun ? "clickable" : undefined}
          onClick={() => onSelectRun?.(r.run_id)}
        >
          <div>
            <b>{phases[r.code] || stages[r.code] || "状态未知"}</b>
            <small>
              {action[r.action]} · {short(r.run_id)}　账号 {short(r.account_id)}
            </small>
          </div>
          <div>
            {new Date(r.at * 1000).toLocaleString("zh-CN", { hour12: false })}
            {r.action !== "auth" &&
              r.code !== "launch_failed" &&
              !phases[r.code] && (
                <small>
                  {r.count_text === "未统计" ? "文件数未统计" : r.count_text}
                </small>
              )}
          </div>
        </article>
      ))}
      {visible >= rows.length && older && rows.length > 0 && (
        <button
          className="light"
          onClick={() => {
            freeze(snapshot ?? rows[0].seq);
            jump(rows[rows.length - 1].seq);
          }}
        >
          查看上一页
        </button>
      )}
      {visible < rows.length && (
        <button className="light" onClick={() => show(visible + 50)}>
          显示更早事件
        </button>
      )}
    </>
  );
}
