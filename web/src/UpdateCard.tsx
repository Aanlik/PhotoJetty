import { useEffect, useRef, useState } from "react";
import { ArrowUpCircle, CheckCircle2, Download, ExternalLink, RefreshCw, AlertTriangle } from "lucide-react";

export type UpdateInfo = {
  current_version: string;
  latest_version: string;
  has_update: boolean;
  release_name: string;
  published_at: string;
  notes: string;
  release_url: string;
  repo_url: string;
  download_url: string | null;
  asset_name: string | null;
  asset_size: number;
  checked_at: number;
  error: string | null;
};

export function StoreUpdateCard({ currentVersion }: { currentVersion: string }) {
  return (
    <section className="card">
      <div className="card-head">
        <div>
          <h2 className="row" style={{ gap: 8 }}>
            <ArrowUpCircle size={18} />
            版本与更新
            <span className="pill muted">当前 v{currentVersion}</span>
          </h2>
          <p className="hint" style={{ margin: "4px 0 0" }}>
            请在飞牛「应用中心 → 已安装」中为 PhotoJetty 检查并安装更新。
          </p>
        </div>
      </div>
    </section>
  );
}

function fmtSize(bytes: number) {
  if (!bytes || bytes <= 0) return "";
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function UpdateCard({
  currentVersion,
  api,
  nativeHost = false,
}: {
  currentVersion: string;
  api: (op: string, data?: object) => Promise<any>;
  nativeHost?: boolean;
}) {
  const [info, setInfo] = useState<UpdateInfo | null>(null);
  const [busy, setBusy] = useState(false);
  const reqIdRef = useRef(0);

  async function check(force: boolean) {
    const reqId = ++reqIdRef.current;
    setBusy(true);
    try {
      const res: UpdateInfo = await api("update-check", { force });
      if (reqId === reqIdRef.current) setInfo(res);
    } catch {
      if (reqId === reqIdRef.current) {
        setInfo({
          current_version: currentVersion,
          latest_version: "",
          has_update: false,
          release_name: "",
          published_at: "",
          notes: "",
          release_url: "https://github.com/Aanlik/PhotoJetty/releases",
          repo_url: "https://github.com/Aanlik/PhotoJetty",
          download_url: null,
          asset_name: null,
          asset_size: 0,
          checked_at: Math.floor(Date.now() / 1000),
          error: "检查更新请求失败，请稍后重试。",
        });
      }
    } finally {
      if (reqId === reqIdRef.current) setBusy(false);
    }
  }

  useEffect(() => {
    void check(false);
  }, []);

  const repoUrl = info?.repo_url || "https://github.com/Aanlik/PhotoJetty";
  const releaseUrl = info?.release_url || `${repoUrl}/releases`;
  const publishedText =
    info?.published_at && !Number.isNaN(Date.parse(info.published_at))
      ? new Date(info.published_at).toLocaleString("zh-CN", { hour12: false })
      : "";

  return (
    <section className="card">
      <div className="card-head">
        <div>
          <h2 className="row" style={{ gap: 8 }}>
            <ArrowUpCircle size={18} />
            版本与更新
            <span className="pill muted">当前 v{info?.current_version || currentVersion}</span>
            {info && !info.error && (
              <span className={`pill ${info.has_update ? "info" : "ok"}`}>
                {info.has_update ? `发现新版本 v${info.latest_version}` : "已是最新版本"}
              </span>
            )}
            {info?.error && <span className="pill warn">检查失败</span>}
          </h2>
          <p className="hint" style={{ margin: "4px 0 0" }}>
            从 GitHub Releases 只读检查最新版本并预览更新内容，不会自动修改已安装文件。
          </p>
        </div>
        <button type="button" className="btn-ghost btn-sm" disabled={busy} onClick={() => void check(true)}>
          <RefreshCw size={14} /> {busy ? "检查中…" : "重新检查更新"}
        </button>
      </div>

      {info?.error && (
        <div className="perm-banner bad" style={{ marginTop: 8 }}>
          <AlertTriangle size={16} />
          <div>
            <strong>无法获取最新版本信息</strong>
            <small>{info.error}</small>
          </div>
        </div>
      )}

      {info && !info.error && (
        <div style={{ marginTop: 12 }}>
          <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
            <div className="row" style={{ gap: 8 }}>
              {info.has_update ? <ArrowUpCircle size={17} /> : <CheckCircle2 size={17} />}
              <strong>{info.release_name || `v${info.latest_version}`}</strong>
            </div>
            {publishedText && <small>发布时间：{publishedText}</small>}
          </div>

          <div style={{ marginTop: 12 }}>
            <small style={{ marginBottom: 6 }}>更新内容预览</small>
            <pre className="release-notes">{info.notes || "暂无更新说明。"}</pre>
          </div>
        </div>
      )}

      <div className="btn-group" style={{ marginTop: 14 }}>
        {info?.download_url && (
          <a
            className="btn-link"
            href={info.download_url}
            download
            target="_blank"
            rel="noopener noreferrer"
          >
            <Download size={15} />
            直接下载安装包（{info.asset_name}
            {info.asset_size ? ` · ${fmtSize(info.asset_size)}` : ""}）
          </a>
        )}
        <a className="btn-ghost-link" href={releaseUrl} target="_blank" rel="noopener noreferrer">
          <ExternalLink size={14} /> 查看 Release 页面
        </a>
        <a className="btn-ghost-link" href={repoUrl} target="_blank" rel="noopener noreferrer">
          <ExternalLink size={14} /> GitHub 项目地址
        </a>
      </div>

      {nativeHost && (
        <div className="perm-banner info" style={{ marginTop: 14 }}>
          <small>
            侧载版升级：从 Release 页面下载对应的 <code>.fpk</code>，再到飞牛「应用中心 → 手动安装」覆盖升级。
          </small>
        </div>
      )}
    </section>
  );
}
