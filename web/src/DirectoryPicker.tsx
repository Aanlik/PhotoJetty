import { useEffect, useRef, useState } from "react";
import { AlertTriangle, CheckCircle2, Folder, FolderPlus, HardDrive, Info, RefreshCw, X } from "lucide-react";

export type ArchivePermission = {
  ok: boolean;
  writable: boolean;
  needs_rebind?: boolean;
  free_bytes: number;
  total_bytes: number;
  reason: string | null;
};

export type ArchiveRoot = {
  id: string;
  label: string;
  host_path: string;
  container_path: string;
  permission: ArchivePermission;
};

type DirEntry = {
  name: string;
  file_count: number;
  occupied: boolean;
};

export function fmtGB(bytes: number) {
  if (!bytes || bytes <= 0) return "0 GB";
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(0)} MB`;
  return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
}

export function DirectoryPicker({
  api,
  current,
  currentRoot,
  onSelect,
  onClose,
}: {
  api: (op: string, data?: object) => Promise<any>;
  current?: string;
  currentRoot?: string;
  onSelect: (name: string, rootId?: string) => void;
  onClose: () => void;
}) {
  const [selectedRoot, setSelectedRoot] = useState<string>(currentRoot || "default");
  const [roots, setRoots] = useState<ArchiveRoot[]>([]);
  const [rootLabel, setRootLabel] = useState("");
  const [perm, setPerm] = useState<ArchivePermission | null>(null);
  const [rootOccupied, setRootOccupied] = useState(false);
  const [dirs, setDirs] = useState<DirEntry[]>([]);
  const [newName, setNewName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const [loadedRoot, setLoadedRoot] = useState<string | null>(null);
  const ready = !busy && loadedRoot === selectedRoot;
  const reqIdRef = useRef(0);
  const dialog = useRef<HTMLDialogElement>(null);

  function close() {
    dialog.current?.close();
    onClose();
  }

  async function load(rootId: string, create?: string) {
    const reqId = ++reqIdRef.current;
    setBusy(true);
    setLoadedRoot(null);
    setDirs([]);
    setPerm(null);
    setError("");
    try {
      const payload: Record<string, string> = { root: rootId };
      if (create) payload.create = create;
      const res = await api("archive-dirs", payload);
      if (reqId !== reqIdRef.current) return;
      if (Array.isArray(res.roots)) setRoots(res.roots);
      if (typeof res.currentRoot === "string" && res.currentRoot && res.currentRoot !== rootId) {
        setSelectedRoot(res.currentRoot);
      }
      setLoadedRoot(res.currentRoot || null);
      setRootLabel(res.rootLabel || "");
      setRootOccupied(Boolean(res.rootOccupied));
      if (res.permission) setPerm(res.permission);
      setDirs(res.dirs ?? []);
      if (create && res.currentRoot === rootId && res.permission?.ok) {
        onSelect(create, rootId === "default" ? undefined : rootId);
        close();
      }
    } catch {
      if (reqId !== reqIdRef.current) return;
      setError(
        create
          ? "创建目录失败：名称不能含斜杠、以点开头、以 trial- 开头，或目录当前只读。"
          : "无法读取 NAS 目录列表，请检查存储挂载与权限。",
      );
    } finally {
      if (reqId === reqIdRef.current) setBusy(false);
    }
  }

  async function rebindRoot(rootId: string) {
    const reqId = ++reqIdRef.current;
    setBusy(true);
    setLoadedRoot(null);
    setError("");
    try {
      await api("rebind-root", { root_id: rootId });
      if (reqId === reqIdRef.current) await load(rootId);
    } catch {
      if (reqId !== reqIdRef.current) return;
      setError("重新绑定目录失败，请确认目录存在且具有读写权限。");
      setBusy(false);
    }
  }

  useEffect(() => {
    void load(currentRoot || "default");
    return () => { ++reqIdRef.current; };
  }, []);
  useEffect(() => {
    const picker = dialog.current!;
    picker.showModal();
    return () => picker.close();
  }, []);

  return (
    <dialog
      className="directory-dialog"
      ref={dialog}
      aria-label="选择 NAS 本地目录"
      onCancel={(event) => {
        event.preventDefault();
        close();
      }}
    >
      <div className="dir-picker">
        <div className="card-head">
          <div>
            <h2>选择 NAS 本地目录</h2>
            <small>先选已授权的根目录，可直接存入根目录，或选/新建子目录</small>
          </div>
          <div className="btn-group">
            <button type="button" className="btn-ghost btn-sm" onClick={() => void load(selectedRoot)} disabled={busy}>
              <RefreshCw size={14} /> 刷新
            </button>
            <button type="button" className="btn-ghost btn-sm" onClick={close} aria-label="关闭">
              <X size={14} />
            </button>
          </div>
        </div>

        {roots.length > 0 && (
          <div className="root-tabs" role="tablist" aria-label="已授权 NAS 根目录">
            {roots.map((r) => (
              <button
                key={r.id}
                type="button"
                role="tab"
                aria-selected={selectedRoot === r.id}
                className={`root-tab ${selectedRoot === r.id ? "active" : ""}`}
                onClick={() => { setSelectedRoot(r.id); void load(r.id); }}
              >
                <span className="root-tab-top">
                  <HardDrive size={14} />
                  <strong>{r.label}</strong>
                  <span className={`pill ${r.permission.ok ? "ok" : "bad"}`}>
                    {r.permission.ok ? "可读写" : r.permission.writable ? "空间不足" : "只读/异常"}
                  </span>
                </span>
                <small>{r.host_path}</small>
              </button>
            ))}
          </div>
        )}

        {error && <p className="inline-error">{error}</p>}
        {!busy && !error && roots.length === 0 ? (
          <div className="auth-guide">
            <h3>尚未授权任何 NAS 目录</h3>
            <p className="hint" style={{ margin: "4px 0 8px" }}>
              本版本不再自动创建多余的默认共享文件夹。请先按以下步骤授权你希望存放照片的目录：
            </p>
            <ol className="auth-steps">
              <li>打开飞牛桌面「应用中心」→ 找到「PhotoJetty」→ 点击「应用权限」；</li>
              <li>在「可访问文件夹」中添加照片存放目录，并将权限设置为「读写」；</li>
              <li>保存后回到此处，点击右上角「刷新」即可选用（无需重启应用）。</li>
            </ol>
          </div>
        ) : (
          <>
            {perm && (
              <div className={`perm-banner ${perm.ok ? "ok" : "bad"}`}>
                {perm.ok ? <CheckCircle2 size={16} /> : <AlertTriangle size={16} />}
                <div>
                  <strong>{perm.ok ? `「${rootLabel || "当前目录"}」可读写` : `「${rootLabel || "当前目录"}」权限检查未通过`}</strong>
                  <small>
                    {perm.ok
                      ? `可用空间 ${fmtGB(perm.free_bytes)} / 总计 ${fmtGB(perm.total_bytes)}`
                      : perm.reason || "请在飞牛「应用权限」中检查该目录是否授予「读写」权限。"}
                  </small>
                </div>
                {!perm.ok && perm.needs_rebind && (
                  <button
                    type="button"
                    className="btn-sm"
                    disabled={busy}
                    onClick={() => void rebindRoot(selectedRoot)}
                  >
                    重新绑定目录
                  </button>
                )}
              </div>
            )}

            <div className="perm-banner info">
              <Info size={16} />
              <small>
                在飞牛「应用设置 → 应用权限」勾选新的 NAS 文件夹并授予「读写」权限后，点击右上角「刷新」即可选用。
              </small>
            </div>

            {ready && perm?.ok && (
              <div className="dir-create">
                <input
                  type="text"
                  aria-label="新子目录名称"
                  placeholder="输入新子目录名，例如 家庭相册"
                  value={newName}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      if (!e.nativeEvent.isComposing && newName.trim()) void load(selectedRoot, newName.trim());
                    }
                  }}
                  maxLength={64}
                  onChange={(e) => setNewName(e.target.value)}
                />
                <button type="button" onClick={() => void load(selectedRoot, newName.trim())} disabled={busy || !newName.trim() || perm?.writable === false}>
                  <FolderPlus size={15} /> 新建并选中
                </button>
              </div>
            )}

            <div className="dir-list">
              {ready && perm?.ok && (() => {
                const isRootCurrent = Boolean(
                  selectedRoot === (currentRoot || "default") && current === ".",
                );
                const rootBlocked = rootOccupied && !isRootCurrent;
                return (
                  <button
                    type="button"
                    disabled={rootBlocked}
                    className={`dir-row ${isRootCurrent ? "active" : ""}`}
                    onClick={() => {
                      onSelect(".", selectedRoot === "default" ? undefined : selectedRoot);
                      close();
                    }}
                  >
                    <span className="dir-row-main">
                      <HardDrive size={16} />
                      <strong>直接使用当前根目录（最小权限）</strong>
                      {isRootCurrent && <span className="pill info">当前</span>}
                      {rootBlocked && <span className="pill warn">已被其他任务占用</span>}
                    </span>
                    <small>直接存入「{rootLabel || "根目录"}」</small>
                  </button>
                );
              })()}
              {dirs.length === 0 ? (
                <p className="empty-note">{busy ? "正在读取目录…" : error ? "目录不可选，请重试。" : "当前根目录下还没有子目录，请在上方新建。"}</p>
              ) : (
                dirs.map((d) => {
                  const isCurrent = Boolean(
                    selectedRoot === (currentRoot || "default") &&
                      current &&
                      d.name.toLowerCase() === current.toLowerCase(),
                  );
                  const blocked = d.occupied && !isCurrent;
                  return (
                    <button
                      key={d.name}
                      type="button"
                      disabled={!ready || blocked}
                      className={`dir-row ${isCurrent ? "active" : ""}`}
                      onClick={() => {
                        onSelect(d.name, selectedRoot === "default" ? undefined : selectedRoot);
                        close();
                      }}
                    >
                      <span className="dir-row-main">
                        <Folder size={16} />
                        <strong>{d.name}</strong>
                        {isCurrent && <span className="pill info">当前</span>}
                        {blocked && <span className="pill warn">已被其他任务占用</span>}
                      </span>
                      <small>{d.file_count} 个项目</small>
                    </button>
                  );
                })
              )}
            </div>
          </>
        )}
      </div>
    </dialog>
  );
}
