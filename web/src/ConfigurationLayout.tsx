import type { ReactNode } from "react";
import { Clock, HardDrive, Mail, RefreshCw } from "lucide-react";
import "./configuration.css";

const settingsTabs = [
  { key: "storage", label: "存储与清理", icon: HardDrive },
  { key: "smtp", label: "邮件通知", icon: Mail },
  { key: "notices", label: "通知记录", icon: Clock },
  { key: "update", label: "版本与更新", icon: RefreshCw },
] as const;

export type SettingsTab = typeof settingsTabs[number]["key"];

export function SettingsTabs({ active, onChange }: {
  active: SettingsTab;
  onChange: (tab: SettingsTab) => void;
}) {
  return (
    <div
      className="configuration-tabs"
      role="tablist"
      aria-label="系统设置分类"
      onKeyDown={(event) => {
        const current = settingsTabs.findIndex(({ key }) => key === active);
        let next: number;
        switch (event.key) {
          case "ArrowLeft": next = (current + settingsTabs.length - 1) % settingsTabs.length; break;
          case "ArrowRight": next = (current + 1) % settingsTabs.length; break;
          case "Home": next = 0; break;
          case "End": next = settingsTabs.length - 1; break;
          default: return;
        }
        event.preventDefault();
        onChange(settingsTabs[next].key);
        event.currentTarget.querySelectorAll("button")[next]?.focus();
      }}
    >
      {settingsTabs.map(({ key, label, icon: Icon }) => (
        <button
          type="button"
          role="tab"
          id={`configuration-tab-${key}`}
          aria-selected={active === key}
          aria-controls="configuration-panel"
          tabIndex={active === key ? 0 : -1}
          key={key}
          onClick={() => onChange(key)}
        >
          <Icon size={16} aria-hidden="true" />
          {label}
        </button>
      ))}
    </div>
  );
}

export function SettingsTabPanel({ active, children }: {
  active: SettingsTab;
  children: ReactNode;
}) {
  return (
    <div
      className="configuration-tab-content"
      role="tabpanel"
      id="configuration-panel"
      aria-labelledby={`configuration-tab-${active}`}
      tabIndex={0}
    >
      {children}
    </div>
  );
}

export function SettingsStorageLayout({ storage, retention, trial }: {
  storage: ReactNode;
  retention: ReactNode;
  trial: ReactNode;
}) {
  return (
    <div className="configuration-storage">
      <div className="configuration-storage-main">
        <div className="configuration-storage-check">{storage}</div>
        {trial}
      </div>
      <div className="configuration-storage-policy">
        {retention}
      </div>
    </div>
  );
}
