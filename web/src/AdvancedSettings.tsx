import { useConfirm } from "./ConfirmDialog";
import { useState } from "react";
import { AlertTriangle, RefreshCw, Sparkles } from "lucide-react";

type DiscoveryProbe = { status: string; http_status?: number; returned?: number; errors?: number; deleted?: number; accepted?: number; available?: number; shared?: number };

export type DiscoveryInfo = {
  diagnostics?: Partial<Record<"private" | "shared", DiscoveryProbe>>;
  updated_at: number;
  libraries: string[];
  albums: { name: string; kind: "system" | "user"; key: string | null }[];
};

export type Advanced = {
  size?: "original" | "medium" | "thumb" | "adjusted" | "alternative";
  live_photo_size?: "original" | "adjusted" | "medium" | "thumb";
  force_size?: boolean;
  align_raw?: "as-is" | "original" | "alternative";
  skip_photos?: boolean;
  skip_live_photos?: boolean;
  skip_screenshots?: boolean;
  adp_web_access?: boolean;
  recent?: number;
  folder_structure?: "none" | "{:%Y}" | "{:%Y/%m}" | "{:%Y/%m/%d}" | "{:%Y/%Y-%m}";
  file_match_policy?: "name-id7" | "name-size-dedup-with-suffix";
  live_photo_directory?: string;
  screenshot_directory?: string;
  video_directory?: string;
  xmp_sidecar?: boolean;
  set_exif_datetime?: boolean;
  keep_unicode_in_filenames?: boolean;
  live_photo_mov_filename_policy?: "suffix" | "original";
  exclude_filename?: string[];
  temp_suffix?: ".part" | ".partial" | ".download";
  until_found?: number;
  use_os_locale?: boolean;
  created_after?: string;
  created_before?: string;
  date_timezone?: string;
  archive_timezone?: string;
  library?: string;
  albums?: string[];
  preserve_original_jpeg_extension?: boolean;
  mfa_no_auto_push?: boolean;
  // High-risk delete / quarantine options (opt-in with double confirmation)
  auto_delete?: boolean;
  prune_orphans?: boolean;
  prune_orphans_adopt_existing?: boolean;
  delete_after_download?: boolean;
  keep_icloud_recent_days?: number;
  delete_list?: string;
  delete_list_allow_undated?: boolean;
  delete_list_max?: number;
};

export function cleanAdvanced(raw?: Advanced): Advanced {
  if (!raw) return {};
  const out: Advanced = {};
  if (raw.size) out.size = raw.size;
  if (raw.live_photo_size) out.live_photo_size = raw.live_photo_size;
  if (raw.force_size) out.force_size = true;
  if (raw.align_raw) out.align_raw = raw.align_raw;
  if (raw.skip_photos) out.skip_photos = true;
  if (raw.skip_live_photos) out.skip_live_photos = true;
  if (raw.skip_screenshots) out.skip_screenshots = true;
  if (raw.adp_web_access) out.adp_web_access = true;
  if (typeof raw.recent === "number" && Number.isInteger(raw.recent) && raw.recent >= 1)
    out.recent = raw.recent;
  if (raw.folder_structure) out.folder_structure = raw.folder_structure;
  if (raw.file_match_policy) out.file_match_policy = raw.file_match_policy;
  if (raw.live_photo_directory?.trim())
    out.live_photo_directory = raw.live_photo_directory.trim();
  if (raw.screenshot_directory?.trim())
    out.screenshot_directory = raw.screenshot_directory.trim();
  if (raw.video_directory?.trim())
    out.video_directory = raw.video_directory.trim();
  if (raw.xmp_sidecar) out.xmp_sidecar = true;
  if (raw.set_exif_datetime) out.set_exif_datetime = true;
  if (raw.keep_unicode_in_filenames) out.keep_unicode_in_filenames = true;
  if (raw.live_photo_mov_filename_policy)
    out.live_photo_mov_filename_policy = raw.live_photo_mov_filename_policy;
  const patterns = (raw.exclude_filename ?? [])
    .map((p) => p.trim())
    .filter(Boolean);
  if (patterns.length) out.exclude_filename = patterns;
  if (raw.temp_suffix) out.temp_suffix = raw.temp_suffix;
  if (typeof raw.until_found === "number" && Number.isInteger(raw.until_found) && raw.until_found >= 1)
    out.until_found = raw.until_found;
  if (raw.use_os_locale) out.use_os_locale = true;
  if (raw.created_after?.trim()) out.created_after = raw.created_after.trim();
  if (raw.created_before?.trim()) out.created_before = raw.created_before.trim();
  if (raw.date_timezone?.trim()) out.date_timezone = raw.date_timezone.trim();
  if (raw.archive_timezone?.trim()) out.archive_timezone = raw.archive_timezone.trim();
  if (raw.library?.trim()) out.library = raw.library.trim();
  const albums = (raw.albums ?? []).map((a) => a.trim()).filter(Boolean);
  if (albums.length) out.albums = Array.from(new Set(albums));
  if (raw.preserve_original_jpeg_extension) out.preserve_original_jpeg_extension = true;
  if (raw.mfa_no_auto_push) out.mfa_no_auto_push = true;
  // Destructive options (keep dependent options strictly gated)
  if (raw.auto_delete) out.auto_delete = true;
  if (raw.prune_orphans) {
    out.prune_orphans = true;
    if (raw.prune_orphans_adopt_existing) out.prune_orphans_adopt_existing = true;
  }
  if (raw.delete_after_download) out.delete_after_download = true;
  if (
    typeof raw.keep_icloud_recent_days === "number" &&
    Number.isInteger(raw.keep_icloud_recent_days) &&
    raw.keep_icloud_recent_days >= 0
  )
    out.keep_icloud_recent_days = raw.keep_icloud_recent_days;
  if (raw.delete_list?.trim()) {
    out.delete_list = raw.delete_list.trim();
    if (raw.delete_list_allow_undated) out.delete_list_allow_undated = true;
    if (
      typeof raw.delete_list_max === "number" &&
      Number.isInteger(raw.delete_list_max) &&
      raw.delete_list_max >= 1
    )
      out.delete_list_max = raw.delete_list_max;
  }
  return out;
}

export function hasAdvancedOverrides(raw?: Advanced): boolean {
  return Object.keys(cleanAdvanced(raw)).length > 0;
}

export function destructiveSummary(raw?: Advanced): string[] {
  const adv = cleanAdvanced(raw);
  const items: string[] = [];
  if (adv.auto_delete) items.push("同步删除本地文件（--auto-delete）");
  if (adv.delete_after_download) items.push("下载后删除云端照片（--delete-after-download）");
  if (adv.prune_orphans) items.push("隔离共享图库孤立文件（--prune-orphans）");
  if (adv.prune_orphans_adopt_existing) items.push("接管已有目录并隔离未匹配文件（--prune-orphans-adopt-existing）");
  if (typeof adv.keep_icloud_recent_days === "number")
    items.push(`仅保留云端最近 ${adv.keep_icloud_recent_days} 天（--keep-icloud-recent-days）`);
  if (adv.delete_list?.trim()) items.push(`按清单批量删除：${adv.delete_list.trim()}（--delete-list）`);
  if (adv.delete_list_allow_undated) items.push("允许清单删除无日期照片（--delete-list-allow-undated）");
  if (typeof adv.delete_list_max === "number")
    items.push(`清单单次删除上限 ${adv.delete_list_max}（--delete-list-max）`);
  return items;
}

function destructiveCount(adv: Advanced): number {
  return destructiveSummary(adv).length;
}

type AdvTab = "path" | "library" | "media" | "schedule" | "patches" | "danger";

const TIMEZONES = [
  "Asia/Shanghai",
  "Asia/Hong_Kong",
  "Asia/Taipei",
  "Asia/Tokyo",
  "UTC",
  "America/New_York",
  "Europe/London",
];

export function AdvancedSettingsPanel({
  value,
  videos,
  onChange,
  jpegPatchAvailable = false,
  boundedRetryAvailable = false,
  discovery: initialDiscovery,
  linked = false,
  taskId = "primary",
  onDiscover,
}: {
  value?: Advanced;
  videos: boolean;
  onChange: (next: Advanced) => void;
  jpegPatchAvailable?: boolean;
  boundedRetryAvailable?: boolean;
  discovery?: DiscoveryInfo | null;
  linked?: boolean;
  taskId?: string;
  onDiscover?: (taskId: string) => Promise<DiscoveryInfo>;
}) {
  const confirm = useConfirm();
  const adv = value ?? {};
  const cleaned = cleanAdvanced(adv);
  const count = Object.keys(cleaned).length;
  const dangerCount = destructiveCount(cleaned);
  const [tab, setTab] = useState<AdvTab>("path");
  const [discovery, setDiscovery] = useState<DiscoveryInfo | null>(initialDiscovery ?? null);
  const [discovering, setDiscovering] = useState(false);
  const [discoverError, setDiscoverError] = useState("");

  function update<K extends keyof Advanced>(key: K, next: Advanced[K]) {
    onChange({ ...adv, [key]: next });
  }

  async function confirmDangerToggle<K extends keyof Advanced>(
    key: K,
    checked: boolean,
    label: string,
    consequence: string,
  ) {
    if (!checked) {
      update(key, undefined);
      return;
    }
    if (
      await confirm(
        `高危操作确认：\n\n开启「${label}」后将产生以下后果：\n${consequence}\n\n确定要启用吗？`,
        { action: "启用规则", danger: true },
      )
    ) {
      update(key, true as Advanced[K]);
    }
  }

  async function refreshDiscovery() {
    if (!onDiscover) return;
    setDiscovering(true);
    setDiscoverError("");
    try {
      const next = await onDiscover(taskId);
      setDiscovery(next);
    } catch {
      setDiscoverError("拉取照片库与相册失败，请先确认 Apple 账号已认证且无运行中任务。");
    } finally {
      setDiscovering(false);
    }
  }

  const selectableAlbums = (discovery?.albums ?? []).filter((a) => a.kind === "user" && a.key);
  const selectedAlbums = adv.albums ?? [];

  const tabs: { id: AdvTab; label: string; danger?: boolean; badge?: number }[] = [
    { id: "path", label: "目录与命名" },
    { id: "library", label: "照片库与相册" },
    { id: "media", label: "画质、RAW 与元数据" },
    { id: "schedule", label: "日期、性能与认证" },
    { id: "patches", label: "引擎补丁" },
    { id: "danger", label: "高危：删除与隔离", danger: true, badge: dangerCount || undefined },
  ];

  return (
    <details className="advanced-panel full-span">
      <summary>
        <span>
          高级选项与引擎补丁
          {count > 0 ? `（已自定义 ${count} 项` : "（跟随推荐默认"}
          {dangerCount > 0 ? ` · 含 ${dangerCount} 项高危删除/隔离` : ""}
          {count > 0 ? "）" : "）"}
        </span>
        {dangerCount > 0 && <span className="pill bad">高危参数已开启</span>}
      </summary>
      <div className="advanced-body">
        <div className="adv-tabs" role="tablist" aria-label="高级设置分类">
          {tabs.map((item) => (
            <button
              key={item.id}
              type="button"
              role="tab"
              aria-selected={tab === item.id}
              className={`adv-tab ${item.danger ? "danger" : ""} ${tab === item.id ? "active" : ""}`}
              onClick={() => setTab(item.id)}
            >
              {item.danger && <AlertTriangle size={13} />}
              {item.label}
              {item.badge ? <span className="adv-badge">{item.badge}</span> : null}
            </button>
          ))}
        </div>

        {tab === "path" && (
          <div className="adv-section">
            <p className="hint" style={{ marginTop: 0 }}>
              默认采用 <code>{"{:%Y/%m}"}（按年月）</code> 目录结构与 <code>name-size-dedup-with-suffix（原名优先，重名不同大小才加后缀）</code>。变更命名或目录结构可能导致已有文件重新匹配下载。
            </p>
            <div className="adv-grid-2">
              <label>
                归档目录结构
                <select
                  value={adv.folder_structure ?? ""}
                  onChange={(e) =>
                    update(
                      "folder_structure",
                      (e.target.value || undefined) as Advanced["folder_structure"],
                    )
                  }
                >
                  <option value="">{"默认：{:%Y/%m}（按年月，推荐）"}</option>
                  <option value="{:%Y}">{"{:%Y}（按年，如 2026/）"}</option>
                  <option value="{:%Y/%m}">{"{:%Y/%m}（按年月，如 2026/12/）"}</option>
                  <option value="{:%Y/%m/%d}">{"{:%Y/%m/%d}（按年月日，如 2026/12/25/）"}</option>
                  <option value="{:%Y/%Y-%m}">{"{:%Y/%Y-%m}（按年/年月，如 2026/2026-12/）"}</option>
                  <option value="none">none（平铺，不建子目录）</option>
                </select>
              </label>

              <label>
                文件匹配与命名策略
                <select
                  value={adv.file_match_policy ?? ""}
                  onChange={(e) =>
                    update(
                      "file_match_policy",
                      (e.target.value || undefined) as Advanced["file_match_policy"],
                    )
                  }
                >
                  <option value="">默认：name-size-dedup-with-suffix（原名优先，重名不同大小加后缀）</option>
                  <option value="name-size-dedup-with-suffix">name-size-dedup-with-suffix（原名优先，重名不同大小加后缀）</option>
                  <option value="name-id7">name-id7（文件名追加 7 位唯一 ID，防覆盖）</option>
                </select>
              </label>

              <label>
                实况视频分目录
                <input
                  disabled={!videos}
                  placeholder={videos ? "留空沿用主目录，如 LivePhotos" : "需先在上方开启视频备份"}
                  value={adv.live_photo_directory ?? ""}
                  onChange={(e) => update("live_photo_directory", e.target.value || undefined)}
                />
              </label>

              <label>
                截图分目录
                <input
                  placeholder="留空沿用主目录，如 Screenshots"
                  value={adv.screenshot_directory ?? ""}
                  onChange={(e) => update("screenshot_directory", e.target.value || undefined)}
                />
              </label>

              <label>
                普通视频分目录
                <input
                  disabled={!videos}
                  placeholder={videos ? "留空沿用主目录，如 Videos" : "需先在上方开启视频备份"}
                  value={adv.video_directory ?? ""}
                  onChange={(e) => update("video_directory", e.target.value || undefined)}
                />
              </label>

              <label>
                实况视频命名策略
                <select
                  disabled={!videos}
                  value={adv.live_photo_mov_filename_policy ?? ""}
                  onChange={(e) =>
                    update(
                      "live_photo_mov_filename_policy",
                      (e.target.value || undefined) as Advanced["live_photo_mov_filename_policy"],
                    )
                  }
                >
                  <option value="">默认：suffix（追加 _HEVC 后缀）</option>
                  <option value="suffix">suffix（追加 _HEVC 后缀，避免冲突）</option>
                  <option value="original">original（保留原文件名）</option>
                </select>
              </label>

              <label>
                临时下载文件后缀
                <select
                  value={adv.temp_suffix ?? ""}
                  onChange={(e) =>
                    update("temp_suffix", (e.target.value || undefined) as Advanced["temp_suffix"])
                  }
                >
                  <option value="">默认：.partial（下载中临时后缀）</option>
                  <option value=".partial">.partial（默认推荐）</option>
                  <option value=".part">.part（通用临时后缀）</option>
                  <option value=".download">.download（下载中后缀）</option>
                </select>
              </label>

              <div className="adv-switch-box">
                <label className="row">
                  <input
                    type="checkbox"
                    checked={adv.keep_unicode_in_filenames ?? false}
                    onChange={(e) => update("keep_unicode_in_filenames", e.target.checked || undefined)}
                  />
                  <span>保留文件名中的 Unicode / 中文字符（--keep-unicode-in-filenames）</span>
                </label>
                <small style={{ marginTop: 4 }}>新建任务默认开启；若关闭，纯中文文件名会被清空成隐藏文件（如 .jpg）。</small>
              </div>
            </div>

            <label style={{ marginTop: 4 }}>
              <span>按文件名排除（每行一个通配符模式，如 <code>*.tmp</code>）</span>
              <textarea
                rows={2}
                placeholder="例如：*.tmp"
                value={(adv.exclude_filename ?? []).join("\n")}
                onChange={(e) => {
                  const lines = e.target.value.split("\n");
                  update("exclude_filename", lines.some((l) => l.trim()) ? lines : undefined);
                }}
              />
            </label>
          </div>
        )}

        {tab === "library" && (
          <div className="adv-section">
            <div className="discover-bar">
              <button
                type="button"
                className="btn-ghost btn-sm"
                disabled={!linked || !onDiscover || discovering}
                onClick={() => void refreshDiscovery()}
              >
                <RefreshCw size={14} /> {discovering ? "正在查询…" : "刷新照片库与相册列表"}
              </button>
              {discovery?.updated_at && (
                <small>上次同步：{new Date(discovery.updated_at * 1000).toLocaleString("zh-CN")}</small>
              )}
            </div>
            {discoverError && <p className="inline-error">{discoverError}</p>}
            {!!Object.keys(discovery?.diagnostics ?? {}).length && (
              <details>
                <summary>图库发现诊断（仅状态与数量）</summary>
                <ul>
                  {(["private", "shared"] as const).map(endpoint => {
                    const probe = discovery?.diagnostics?.[endpoint];
                    if (!probe) return null;
                    const labels: Record<string, string> = {
                      ok: "已读取", denied: "访问被拒绝", shape_error: "响应格式异常",
                      request_error: "请求失败", catalog_error: "图库解析失败",
                    };
                    return <li key={endpoint}>{endpoint === "private" ? "私人图库接口" : "共享图库接口"}：
                      {labels[probe.status] ?? "未知"}
                      {probe.http_status !== undefined && `（HTTP ${probe.http_status}）`}
                      {probe.returned !== undefined && `；返回 ${probe.returned}，错误条目 ${probe.errors ?? 0}，已删除 ${probe.deleted ?? 0}`}
                      {probe.accepted !== undefined && `；有效区 ${probe.accepted}`}
                      {probe.available !== undefined && `；可选图库 ${probe.available}，其中共享图库 ${probe.shared ?? 0}`}
                    </li>;
                  })}
                </ul>
              </details>
            )}

            <div className="adv-grid-2">
              <label>
                目标照片库（--library）
                <select
                  value={adv.library ?? ""}
                  onChange={(e) => update("library", e.target.value || undefined)}
                >
                  <option value="">默认：PrimarySync（主照片库）</option>
                  {(discovery?.libraries ?? []).map((lib) => (
                    <option key={lib} value={lib}>{lib}</option>
                  ))}
                  {adv.library && !(discovery?.libraries ?? []).includes(adv.library) && (
                    <option value={adv.library}>{adv.library}（当前保存）</option>
                  )}
                </select>
              </label>

              <label>
                归档目录时区（TZ，影响按年月/日分目录）
                <input
                  placeholder="默认：Asia/Shanghai（上海时间 UTC+8）"
                  list="archive-zones"
                  value={adv.archive_timezone ?? ""}
                  onChange={(e) => update("archive_timezone", e.target.value || undefined)}
                />
                <datalist id="archive-zones">
                  {TIMEZONES.map((z) => (
                    <option key={z} value={z} />
                  ))}
                </datalist>
              </label>
            </div>

            <div className="album-picker" style={{ marginTop: 12 }}>
              <small>指定备份相册（留空表示备份全部照片；系统相册与重名相册已自动排除）</small>
              {selectableAlbums.length > 0 ? (
                <div className="album-chips">
                  {selectableAlbums.map((alb) => {
                    const key = alb.key as string;
                    const active = selectedAlbums.includes(key);
                    return (
                      <label key={key} className={`album-chip ${active ? "active" : ""}`}>
                        <input
                          type="checkbox"
                          checked={active}
                          onChange={(e) => {
                            const next = e.target.checked
                              ? [...selectedAlbums, key]
                              : selectedAlbums.filter((x) => x !== key);
                            update("albums", next.length ? next : undefined);
                          }}
                        />
                        {alb.name}
                      </label>
                    );
                  })}
                </div>
              ) : (
                <p className="hint" style={{ margin: "6px 0 0" }}>
                  {discovery ? "未发现可无歧义选择的用户相册。" : "点击上方按钮读取 iCloud 照片库与相册。"}
                </p>
              )}
            </div>
          </div>
        )}

        {tab === "media" && (
          <div className="adv-section">
            <div className="adv-grid-2">
              <label>
                图片下载尺寸（--size）
                <select
                  value={adv.size ?? ""}
                  onChange={(e) => update("size", (e.target.value || undefined) as Advanced["size"])}
                >
                  <option value="">默认：original（原图）</option>
                  <option value="original">original（原图，最高画质）</option>
                  <option value="adjusted">adjusted（编辑调整后的版本）</option>
                  <option value="alternative">alternative（备选格式）</option>
                  <option value="medium">medium（中等画质）</option>
                  <option value="thumb">thumb（缩略图）</option>
                </select>
              </label>

              <label>
                实况视频尺寸（--live-photo-size）
                <select
                  disabled={!videos}
                  value={adv.live_photo_size ?? ""}
                  onChange={(e) =>
                    update(
                      "live_photo_size",
                      (e.target.value || undefined) as Advanced["live_photo_size"],
                    )
                  }
                >
                  <option value="">默认：original（原始视频）</option>
                  <option value="original">original（原始视频）</option>
                  <option value="adjusted">adjusted（编辑调整后）</option>
                  <option value="medium">medium（中等画质）</option>
                  <option value="thumb">thumb（缩略图）</option>
                </select>
              </label>

              <label>
                RAW 与 JPEG 配对策略（--align-raw）
                <select
                  value={adv.align_raw ?? ""}
                  onChange={(e) =>
                    update("align_raw", (e.target.value || undefined) as Advanced["align_raw"])
                  }
                >
                  <option value="">默认：as-is（保持原样）</option>
                  <option value="as-is">as-is（保持原样，不改变配对）</option>
                  <option value="original">original（RAW 优先，同时下 JPEG）</option>
                  <option value="alternative">alternative（JPEG 优先）</option>
                </select>
              </label>
            </div>

            <div className="adv-checks-grid">
              <label className="adv-check-card">
                <input
                  type="checkbox"
                  checked={adv.force_size ?? false}
                  onChange={(e) => update("force_size", e.target.checked || undefined)}
                />
                <div>
                  <strong>严格限制尺寸回退（--force-size）</strong>
                  <small>仅下载所选尺寸，缺少时不自动回退到原图。</small>
                </div>
              </label>
              <label className="adv-check-card">
                <input
                  type="checkbox"
                  disabled={!videos}
                  checked={adv.skip_photos ?? false}
                  onChange={(e) => update("skip_photos", e.target.checked || undefined)}
                />
                <div>
                  <strong>跳过静态照片（--skip-photos）</strong>
                  <small>仅备份视频（需先开启视频范围）。</small>
                </div>
              </label>
              <label className="adv-check-card">
                <input
                  type="checkbox"
                  disabled={!videos}
                  checked={adv.skip_live_photos ?? false}
                  onChange={(e) => update("skip_live_photos", e.target.checked || undefined)}
                />
                <div>
                  <strong>单独跳过实况动态视频（--skip-live-photos）</strong>
                  <small>保留普通视频与静态照片，仅不下载 Live Photo 动态 MOV。</small>
                </div>
              </label>
              <label className="adv-check-card">
                <input
                  type="checkbox"
                  checked={adv.skip_screenshots ?? false}
                  onChange={(e) => update("skip_screenshots", e.target.checked || undefined)}
                />
                <div>
                  <strong>跳过屏幕截图（--skip-screenshots）</strong>
                  <small>不下载手机截屏文件，节省空间。</small>
                </div>
              </label>
              <label className="adv-check-card">
                <input
                  type="checkbox"
                  checked={adv.xmp_sidecar ?? false}
                  onChange={(e) => update("xmp_sidecar", e.target.checked || undefined)}
                />
                <div>
                  <strong>导出 XMP 侧车文件（--xmp-sidecar）</strong>
                  <small>随照片生成包含标题、描述等元数据的 .xmp 文件。</small>
                </div>
              </label>
              <label className="adv-check-card">
                <input
                  type="checkbox"
                  checked={adv.set_exif_datetime ?? false}
                  onChange={(e) => update("set_exif_datetime", e.target.checked || undefined)}
                />
                <div>
                  <strong>缺失时补写 EXIF 拍摄时间（--set-exif-datetime）</strong>
                  <small>若原文件缺少 DateTimeOriginal，按创建时间补写。</small>
                </div>
              </label>
            </div>
          </div>
        )}

        {tab === "schedule" && (
          <div className="adv-section">
            <div className="adv-grid-2">
              <label>
                起始创建日期（含当天）
                <input
                  type="date"
                  value={adv.created_after ?? ""}
                  onChange={(e) => update("created_after", e.target.value || undefined)}
                />
              </label>
              <label>
                结束创建日期（含当天）
                <input
                  type="date"
                  value={adv.created_before ?? ""}
                  onChange={(e) => update("created_before", e.target.value || undefined)}
                />
              </label>
              <label>
                日期筛选时区（IANA）
                <input
                  placeholder="默认：Asia/Shanghai（上海时间 UTC+8）"
                  list="archive-zones"
                  value={adv.date_timezone ?? ""}
                  onChange={(e) => update("date_timezone", e.target.value || undefined)}
                />
              </label>
              <label>
                仅备份最近 N 项（--recent，可选）
                <input
                  type="number"
                  min={1}
                  placeholder="留空表示备份全部照片"
                  value={adv.recent ?? ""}
                  onChange={(e) => {
                    const v = e.target.value.trim();
                    update("recent", v ? Number(v) : undefined);
                  }}
                />
              </label>
              <label>
                连续已存在 N 项后停止（--until-found）
                <input
                  type="number"
                  min={1}
                  placeholder="留空表示完整扫描"
                  value={adv.until_found ?? ""}
                  onChange={(e) => {
                    const v = e.target.value.trim();
                    update("until_found", v ? Number(v) : undefined);
                  }}
                />
              </label>
            </div>
            {typeof adv.until_found === "number" && adv.until_found >= 1 && (
              <p role="status" className="status-note">
                已启用提前停止：可能漏掉较早未备份的资产，不代表全库已校验。
              </p>
            )}
            <div className="adv-checks-grid">
              <label className="adv-check-card">
                <input
                  type="checkbox"
                  checked={adv.use_os_locale ?? false}
                  onChange={(e) => update("use_os_locale", e.target.checked || undefined)}
                />
                <div>
                  <strong>日志日期使用系统区域设置（--use-os-locale）</strong>
                  <small>让引擎输出日期遵循容器/系统 Locale。</small>
                </div>
              </label>
              <label className="adv-check-card">
                <input
                  type="checkbox"
                  checked={adv.adp_web_access ?? false}
                  onChange={(e) => update("adp_web_access", e.target.checked || undefined)}
                />
                <div>
                  <strong>高级数据保护网页访问（--adp-web-access）</strong>
                  <small>Apple ID 开启「高级数据保护（ADP）」时需启用，并在苹果设备上同意访问。</small>
                </div>
              </label>
              <label className="adv-check-card">
                <input
                  type="checkbox"
                  checked={adv.mfa_no_auto_push ?? false}
                  onChange={(e) => update("mfa_no_auto_push", e.target.checked || undefined)}
                />
                <div>
                  <strong>认证时不自动推送验证码（--mfa-no-auto-push）</strong>
                  <small>登录时改为手动选择短信/设备验证码方式。</small>
                </div>
              </label>
            </div>
          </div>
        )}

        {tab === "patches" && (
          <div className="adv-section">
            <div className="patch-grid">
              <label className={`patch-card ${adv.preserve_original_jpeg_extension ? "on" : ""}`}>
                <input
                  type="checkbox"
                  disabled={!jpegPatchAvailable}
                  checked={adv.preserve_original_jpeg_extension ?? false}
                  onChange={(e) =>
                    update("preserve_original_jpeg_extension", e.target.checked || undefined)
                  }
                />
                <div>
                  <strong>
                    <Sparkles size={13} style={{ display: "inline", verticalAlign: "-2px", marginRight: 4 }} />
                    保留原始 .JPEG 扩展名
                  </strong>
                  <small>
                    {jpegPatchAvailable
                      ? "仅对 public.jpeg 原图且原始后缀为 .JPEG/.jpeg 生效，其余格式与尺寸不变。"
                      : "当前引擎镜像不包含此补丁。"}
                  </small>
                </div>
                <span className={`pill ${jpegPatchAvailable ? "ok" : "muted"}`}>
                  {jpegPatchAvailable ? "可用" : "未内置"}
                </span>
              </label>
              <div className="patch-card info-only">
                <div>
                  <strong>有限重试保护（--bounded-retry）</strong>
                  <small>
                    {boundedRetryAvailable
                      ? "流传输异常时按 5 秒 → 15 秒最多重试 2 次；用户取消优先立即中止；预算耗尽后中止并触发站内/邮件告警（开启高危删除选项时自动停用）。可在上方「步骤 3：备份范围与运行计划」开启。"
                      : "当前引擎不包含此补丁，暂未开放。"}
                  </small>
                </div>
                <span className={`pill ${boundedRetryAvailable ? "ok" : "muted"}`}>
                  {boundedRetryAvailable ? "可用" : "未启用"}
                </span>
              </div>
            </div>
          </div>
        )}

        {tab === "danger" && (() => {
          const hasCloudDelete = Boolean(
            adv.delete_after_download ||
              typeof adv.keep_icloud_recent_days === "number" ||
              adv.delete_list?.trim(),
          );
          const hasLocalDelete = Boolean(adv.auto_delete || adv.prune_orphans);
          return (
          <div className="adv-section">
            <div className="danger-banner">
              <AlertTriangle size={18} />
              <div>
                <strong>高危操作区：以下命令可能永久删除本地或 iCloud 云端照片</strong>
                <small>
                  冲突文件会保留，其他文件继续备份。删除云端和孤立文件隔离会生成并验证 XMP；同步删除本地文件不强制导出 XMP。默认全部关闭。仅在你完全理解后果、并已做好独立备份后再开启；开启前会弹出二次确认，且仅对正式备份生效。本地同步删除（--auto-delete / --prune-orphans）与删除云端选项互斥，防止双重误删。
                </small>
              </div>
            </div>

            <div className="danger-grid">
              <label className={`danger-card ${adv.auto_delete ? "on" : ""}`}>
                <input
                  type="checkbox"
                  disabled={!adv.auto_delete && hasCloudDelete}
                  checked={adv.auto_delete ?? false}
                  onChange={(e) =>
                    confirmDangerToggle(
                      "auto_delete",
                      e.target.checked,
                      "同步删除本地文件（--auto-delete）",
                      "引擎采用两轮安全确认机制：第 1 次完整扫描仅记录基线不会删除；连续第 2 次完整扫描仍确认照片位于 iCloud「最近删除」且已不在活跃图库后，才会删除 NAS 本地对应文件（无法从本应用撤销）。",
                    )
                  }
                />
                <div>
                  <strong>同步删除本地文件（--auto-delete）</strong>
                  <small>
                    需连续两轮完整扫描生效：首轮仅记录基线、次轮确认位于「最近删除」后才删除 NAS 本地文件，无法从本应用撤销。
                    {!adv.auto_delete && hasCloudDelete ? "（与已选删云端选项互斥）" : ""}
                  </small>
                </div>
              </label>

              <label className={`danger-card ${adv.delete_after_download ? "on" : ""}`}>
                <input
                  type="checkbox"
                  disabled={
                    !adv.delete_after_download &&
                    Boolean(
                      hasLocalDelete ||
                        typeof adv.keep_icloud_recent_days === "number" ||
                        adv.delete_list?.trim(),
                    )
                  }
                  checked={adv.delete_after_download ?? false}
                  onChange={(e) =>
                    confirmDangerToggle(
                      "delete_after_download",
                      e.target.checked,
                      "下载后删除云端照片（--delete-after-download）",
                      "每成功下载一张照片/视频到本地后，会立即将其移入 iCloud「最近删除」，极易造成云端空间内容清空！",
                    )
                  }
                />
                <div>
                  <strong>下载后删除云端照片（--delete-after-download）</strong>
                  <small>
                    后果：每下载成功一张即从 iCloud 移入「最近删除」，属于极高风险操作。
                    {!adv.delete_after_download && hasLocalDelete ? "（与本地同步删除互斥）" : ""}
                  </small>
                </div>
              </label>

              <label className={`danger-card ${adv.prune_orphans ? "on" : ""}`}>
                <input
                  type="checkbox"
                  disabled={!adv.prune_orphans && hasCloudDelete}
                  checked={adv.prune_orphans ?? false}
                  onChange={async (e) => {
                    if (!e.target.checked) {
                      onChange({
                        ...adv,
                        prune_orphans: undefined,
                        prune_orphans_adopt_existing: undefined,
                      });
                    } else if (
                      await confirm(
                        "高危操作确认：\n\n开启「隔离共享图库孤立文件（--prune-orphans）」后，共享图库中已消失的本地受跟踪文件会被移入 .icloudpd-pruned/ 隔离目录。\n\n确定要启用吗？",
                        { action: "启用规则", danger: true },
                      )
                    ) {
                      update("prune_orphans", true);
                    }
                  }}
                />
                <div>
                  <strong>隔离共享图库孤立文件（--prune-orphans）</strong>
                  <small>
                    后果：共享图库中消失的本地文件会被移入 <code>.icloudpd-pruned/</code> 隔离目录。（注意：引擎要求同时在「照片库与相册」中指定目标照片库 <code>--library</code>，且不可与 <code>--delete-after-download</code> / <code>--keep-icloud-recent-days</code> 混用。）
                    {!adv.prune_orphans && hasCloudDelete ? "（与已选删云端选项互斥）" : ""}
                  </small>
                </div>
              </label>

              <label className={`danger-card ${adv.prune_orphans_adopt_existing && adv.prune_orphans ? "on" : ""}`}>
                <input
                  type="checkbox"
                  disabled={!adv.prune_orphans}
                  checked={Boolean(adv.prune_orphans && adv.prune_orphans_adopt_existing)}
                  onChange={(e) =>
                    confirmDangerToggle(
                      "prune_orphans_adopt_existing",
                      e.target.checked,
                      "接管已有目录并隔离未匹配文件（--prune-orphans-adopt-existing）",
                      "未匹配的本地文件会先进入待复核。只有你明确批准、且下次备份再次核对通过，文件才会移入隔离区。",
                    )
                  }
                />
                <div>
                  <strong>接管已有目录并隔离未匹配文件（--prune-orphans-adopt-existing）</strong>
                  <small>未匹配的本地文件不会自动移动。请在冲突处理中批准，再由下一次备份复核并隔离。</small>
                </div>
              </label>

              <label className={`danger-card input-card ${typeof adv.keep_icloud_recent_days === "number" ? "on" : ""}`}>
                <div style={{ width: "100%" }}>
                  <strong>仅保留云端最近 N 天（--keep-icloud-recent-days）</strong>
                  <small>
                    后果：超过指定天数的云端照片在下载成功后会被从 iCloud 移入「最近删除」。留空关闭（保存时会再次确认）。
                    {typeof adv.keep_icloud_recent_days !== "number" && hasLocalDelete ? "（与本地同步删除互斥）" : ""}
                  </small>
                  <input
                    type="number"
                    min={0}
                    max={36500}
                    disabled={
                      typeof adv.keep_icloud_recent_days !== "number" &&
                      Boolean(hasLocalDelete || adv.delete_after_download || adv.delete_list?.trim())
                    }
                    placeholder="留空表示关闭（不删除云端）"
                    value={adv.keep_icloud_recent_days ?? ""}
                    onChange={(e) => {
                      const v = e.target.value.trim();
                      update("keep_icloud_recent_days", v ? Number(v) : undefined);
                    }}
                  />
                </div>
              </label>

              <label className={`danger-card input-card ${adv.delete_list?.trim() ? "on" : ""}`}>
                <div style={{ width: "100%" }}>
                  <strong>按清单批量删除（--delete-list）</strong>
                  <small>
                    后果：读取备份目录下指定文件名清单（仅限相对文件名，禁含路径分隔符），将列出的照片从 iCloud 删除（保存时会再次确认）。
                    {!adv.delete_list?.trim() && hasLocalDelete ? "（与本地同步删除互斥）" : ""}
                  </small>
                  <input
                    type="text"
                    disabled={
                      !adv.delete_list?.trim() &&
                      Boolean(
                        hasLocalDelete ||
                          adv.delete_after_download ||
                          typeof adv.keep_icloud_recent_days === "number",
                      )
                    }
                    placeholder="留空表示关闭，如 delete-list.txt"
                    value={adv.delete_list ?? ""}
                    onChange={(e) => {
                      const next = e.target.value;
                      if (!next.trim()) {
                        onChange({
                          ...adv,
                          delete_list: undefined,
                          delete_list_allow_undated: undefined,
                          delete_list_max: undefined,
                        });
                      } else {
                        update("delete_list", next);
                      }
                    }}
                  />
                </div>
              </label>

              <label className={`danger-card ${adv.delete_list_allow_undated && adv.delete_list?.trim() ? "on" : ""}`}>
                <input
                  type="checkbox"
                  disabled={!adv.delete_list?.trim()}
                  checked={Boolean(adv.delete_list?.trim() && adv.delete_list_allow_undated)}
                  onChange={(e) =>
                    confirmDangerToggle(
                      "delete_list_allow_undated",
                      e.target.checked,
                      "允许清单删除无日期照片（--delete-list-allow-undated）",
                      "配合 --delete-list 使用，跳过创建日期校验，可能误删无日期或日期异常的资产。",
                    )
                  }
                />
                <div>
                  <strong>允许清单删除无日期照片（--delete-list-allow-undated）</strong>
                  <small>后果：配合 <code>--delete-list</code> 使用时跳过日期保护校验，扩大误删风险。</small>
                </div>
              </label>

              <label className={`danger-card input-card ${typeof adv.delete_list_max === "number" && adv.delete_list?.trim() ? "on" : ""}`}>
                <div style={{ width: "100%" }}>
                  <strong>清单单次删除上限（--delete-list-max）</strong>
                  <small>说明：配合 <code>--delete-list</code> 使用，限制单次运行最多允许删除的条目数（1–100000）。</small>
                  <input
                    type="number"
                    min={1}
                    max={100000}
                    disabled={!adv.delete_list?.trim()}
                    placeholder={adv.delete_list?.trim() ? "留空跟随引擎默认" : "需先填写 --delete-list 文件名"}
                    value={adv.delete_list_max ?? ""}
                    onChange={(e) => {
                      const v = e.target.value.trim();
                      update("delete_list_max", v ? Number(v) : undefined);
                    }}
                  />
                </div>
              </label>
            </div>
          </div>
          );
        })()}

        {count > 0 && (
          <div className="adv-footer">
            <button type="button" className="btn-ghost btn-sm" onClick={() => onChange({})}>
              恢复全部高级默认为推荐值
            </button>
          </div>
        )}
      </div>
    </details>
  );
}
