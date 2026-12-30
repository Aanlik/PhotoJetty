import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { ArrowUpCircle, CheckCircle2, Download, ExternalLink, RefreshCw, AlertTriangle } from "lucide-react";
import { useAlert } from "./ConfirmDialog";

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

function VersionIdentity({ version, channel, children }: {
  version: string;
  channel: string;
  children?: ReactNode;
}) {
  return (
    <div className="configuration-version-identity">
      <span className="configuration-version-icon"><ArrowUpCircle size={22} aria-hidden="true" /></span>
      <div>
        <small>当前版本 · {channel}</small>
        <h2>PhotoJetty {version}</h2>
        {children}
      </div>
    </div>
  );
}

export function StoreUpdateCard({ currentVersion }: { currentVersion: string }) {
  return (
    <section className="card configuration-version">
      <VersionIdentity version={currentVersion} channel="飞牛应用中心" />
      <p className="hint">
        请在飞牛「应用中心 → 已安装」中为 PhotoJetty 检查并安装更新。
      </p>
    </section>
  );
}

function fmtSize(bytes: number) {
  if (!bytes || bytes <= 0) return "";
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function resultTitle(info: UpdateInfo) {
  if (info.error) return "检查更新失败";
  if (info.has_update) return `发现新版本 v${info.latest_version}`;
  return info.current_version.replace(/^v/i, "") === info.latest_version ? "已是最新版本" : "没有可用更新";
}

type UpdateApi = (op: string, data?: object) => Promise<any>;

export function useUpdateCheck(api: UpdateApi, currentVersion: string, enabled: boolean) {
  const [info, setInfo] = useState<UpdateInfo | null>(null);
  const [busy, setBusy] = useState(false);
  const [offer, setOffer] = useState<UpdateInfo | null>(null);
  const reqIdRef = useRef(0);

  const check = useCallback(async (force: boolean) => {
    const reqId = ++reqIdRef.current;
    if (force) {
      setBusy(true);
      setOffer(null);
    }
    let result: UpdateInfo;
    try {
      result = await api("update-check", { force });
      if (!result?.error && (!result?.latest_version || !result.current_version || typeof result.has_update !== "boolean")) {
        throw new Error("Missing release information");
      }
    } catch {
      result = {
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
        error: "未能获取版本信息，请稍后重试。",
      };
    }
    if (reqId !== reqIdRef.current) return;
    setInfo(result);
    if (force) {
      setBusy(false);
    } else if (result.has_update && !result.error) {
      try {
        if (sessionStorage.getItem("pj_dismissed_update") === result.latest_version) return;
      } catch {
        // Show the offer even if storage is unavailable.
      }
      setOffer(result);
    }
    return result;
  }, [api, currentVersion]);

  useEffect(() => {
    setInfo(null);
    setOffer(null);
    setBusy(false);
    if (enabled) void check(false);
    return () => { reqIdRef.current += 1; };
  }, [check, enabled]);
  return { info, busy, offer, dismissOffer: () => setOffer(null), recheck: () => check(true) };
}

export function UpdateCard({
  currentVersion,
  info,
  busy,
  recheck,
  nativeHost = false,
}: {
  currentVersion: string;
  info: UpdateInfo | null;
  busy: boolean;
  recheck: () => Promise<UpdateInfo | undefined>;
  nativeHost?: boolean;
}) {
  const checkButton = useRef<HTMLButtonElement>(null);
  const alert = useAlert();

  async function check() {
    const result = await recheck();
    if (!result || !checkButton.current) return;
    await alert(resultTitle(result), result.error || (
      result.has_update
        ? `当前版本 v${result.current_version}。请在「版本与更新」查看更新内容和下载方式。`
        : result.current_version.replace(/^v/i, "") === result.latest_version
          ? `当前版本 v${result.current_version}。无需更新。`
          : `当前版本 v${result.current_version} 高于发布版 v${result.latest_version}，无需更新。`
    ));
    checkButton.current?.focus();
  }

  const repoUrl = info?.repo_url || "https://github.com/Aanlik/PhotoJetty";
  const releaseUrl = info?.release_url || `${repoUrl}/releases`;
  const publishedText =
    info?.published_at && !Number.isNaN(Date.parse(info.published_at))
      ? new Date(info.published_at).toLocaleString("zh-CN", { hour12: false })
      : "";

  return (
    <section className="card configuration-version">
      <div className="card-head">
        <VersionIdentity version={info?.current_version || currentVersion} channel="GitHub Releases">
          {info && !info.error && (
            <span className={`pill ${info.has_update ? "info" : "ok"}`}>
              {resultTitle(info)}
            </span>
          )}
          {info?.error && <span className="pill warn">检查失败</span>}
        </VersionIdentity>
        <button ref={checkButton} type="button" className="btn-ghost btn-sm" disabled={busy} onClick={() => void check()}>
          <RefreshCw size={14} /> {busy ? "检查中…" : "重新检查更新"}
        </button>
      </div>
      <p className="hint">检查更新只读取发布信息。下载安装包后，仍需手动安装。</p>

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
        {info?.has_update && !info.error && info.download_url && (
          <a
            className="btn-link"
            href={info.download_url}
            download
            target="_blank"
            rel="noopener noreferrer"
          >
            <Download size={15} />
            <span>
              直接下载安装包
              {info.asset_name && <small>{info.asset_name}{info.asset_size ? ` · ${fmtSize(info.asset_size)}` : ""}</small>}
            </span>
          </a>
        )}
        <a className="btn-ghost-link" href={releaseUrl} target="_blank" rel="noopener noreferrer">
          <ExternalLink size={14} /> 查看 Release 页面
        </a>
        <a className="btn-ghost-link" href={repoUrl} target="_blank" rel="noopener noreferrer">
          <ExternalLink size={14} /> GitHub 项目地址
        </a>
      </div>

      {nativeHost && info?.has_update && !info.error && (
        <div className="perm-banner info" style={{ marginTop: 14 }}>
          <small>
            侧载版升级：从 Release 页面下载对应的 <code>.fpk</code>，再到飞牛「应用中心 → 手动安装」覆盖升级。
          </small>
        </div>
      )}
    </section>
  );
}
