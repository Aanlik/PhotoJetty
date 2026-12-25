import { useState, useRef } from "react";
import type { Advanced } from "./AdvancedSettings";
export type ImportDraft = {
  task: {
    display_name?: string;
    archive_root?: string;
    email: string;
    folder: string;
    region: string;
    videos: boolean | null;
    bounded_retry?: boolean;
    advanced?: Advanced;
  };
  policy?: string;
  blank?: boolean;
  version: string;
  schedule: { mode: "manual" };
};
type Row = {
  values: {
    name?: string;
    email?: string;
    folder?: string;
    videos?: boolean;
    bounded_retry?: boolean;
    region?: string;
  };
  guided: boolean;
  issues: string[];
  disabled: string[];
  unknown: string[];
  review: string[];
};
const warnings: Record<string, string> = {
  existing_account: "账号已存在",
  possible_existing_account: "可能与已有账号重复",
  existing_directory: "目录已被占用",
  directory_conflict: "文件内目录重复",
  name_conflict: "任务名重复",
  account_conflict: "文件内账号重复",
  unsupported_retry: "当前引擎不支持有限重试。请将 bounded_retry 改为 false 后重新导入。",
  invalid_task: "账号、目录、媒体或计划设置无效",
};
export function ImportPreview({
  archiveLabel,
  api,
  edit,
}: {
  archiveLabel?: string;
  edit: (draft: ImportDraft) => void;
  api: (
    op: string,
    data: object,
  ) => Promise<{ rows: Row[]; version: string; draft: ImportDraft | null }>;
}) {
  const picker = useRef<HTMLInputElement>(null);
  const [version, setVersion] = useState("");
  const [draft, select] = useState<ImportDraft | null>(null);
  const [rows, set] = useState<Row[]>([]),
    [error, fail] = useState(""),
    [busy, wait] = useState(false);
  async function read(file: File) {
    select(null);
    set([]);
    fail("");
    wait(true);
    try {
      if (file.size > 8192) throw Error("文件过大，请拆分后再试。");
      const text = new TextDecoder("utf-8", { fatal: true }).decode(
        await file.arrayBuffer(),
      );
      if (
        /(?:password|passwd|secret|token|cookie|session|credential|验证码|密码|会话)\s*["']?\s*=/i.test(
          text,
        )
      )
        throw Error("请先移除密码、验证码和会话字段。");
      const result = await api("import-preview", { text });
      setVersion(result.version);
      set(result.rows);
      select(result.draft);
    } catch (e) {
      fail(
        e instanceof TypeError
          ? "请检查文件编码与网络连接。"
          : (e as Error).message,
      );
    } finally {
      wait(false);
    }
  }
  return (
    <section>
      <h2>导入配置</h2>
      <p>
        选择已脱敏的 PhotoJetty 或 icloudpd-web TOML
        文件。仅预览，不保存、不运行。
      </p>
      <button
        className="light"
        disabled={busy}
        onClick={() => picker.current?.click()}
      >
        选择 TOML 文件
      </button>
      <input
        ref={picker}
        style={{ display: "none" }}
        type="file"
        accept=".toml"
        disabled={busy}
        onChange={(e) => {
          const file = e.target.files?.[0];
          e.target.value = "";
          if (file) void read(file);
        }}
      />

      {busy && <p>正在校验…</p>}
      {error && <p role="alert">{error}</p>}
      {rows.length > 0 && (
        <div aria-live="polite">
          <button
            style={{ marginTop: 12 }}
            className="light"
            onClick={() => {
              set([]);
              select(null);
            }}
          >
            清除预览
          </button>
          {rows.map(
            ({ values: v, issues, review, disabled, unknown, guided }, i) => (
              <div key={i}>
                <hr />
                <h2>
                  {i + 1} · {v.name || v.folder || "待检查任务"}
                </h2>
                {v.email && (
                  <p>
                    {v.email} ·{" "}
                    {v.region
                      ? v.region === "cn"
                        ? "中国大陆"
                        : "国际区"
                      : "需选择区域"}
                  </p>
                )}
                {v.folder ? (
                  <code>{archiveLabel ? "安装时选择：" + archiveLabel + " · 子目录：" : "/archive/"}{v.folder}</code>
                ) : (
                  issues.includes("choose_folder") && (
                    <p>旧目录不沿用，需重新选择备份目录。</p>
                  )
                )}
                {v.videos !== undefined ? (
                  <p>{v.videos ? "照片与视频" : "仅静态照片"}</p>
                ) : (
                  issues.includes("choose_media") && <p>需确认媒体范围</p>
                )}
                {v.bounded_retry && <p>流传输失败时最多重试 2 次</p>}
                {issues
                  .filter((x) => warnings[x])
                  .map((x) => (
                    <p role="alert" key={x}>
                      {warnings[x]}
                    </p>
                  ))}
                {!!review.length && <p>范围待复核：{review.join("、")}</p>}
                {!!disabled.length && <p>保持关闭：{disabled.join("、")}</p>}
                {!!unknown.length && <p>未识别：{unknown.join("、")}</p>}
                {guided && v.email && (
                  <button
                    onClick={() =>
                      edit({
                        policy: v.name,
                        task: {
                          email: v.email!,
                          folder: "",
                          region: "",
                          videos: null,
                        },
                        schedule: { mode: "manual" },
                        version,
                      })
                    }
                  >
                    补全此任务
                  </button>
                )}
              </div>
            ),
          )}
          {draft ? (
            <>
              <p>按预览填入任务配置，计划从手动开始。</p>
              <button onClick={() => edit(draft)}>编辑导入草稿</button>
            </>
          ) : rows.some((row) => row.guided) ? (
            <p>每次只编辑一项，不会合并或批量保存。</p>
          ) : (
            <p>仅可预览。请检查未识别字段、受限设置和待复核范围。</p>
          )}
        </div>
      )}
    </section>
  );
}
