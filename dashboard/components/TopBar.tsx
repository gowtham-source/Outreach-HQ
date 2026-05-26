"use client";

import { IconSend, IconCircleFilled, IconRefresh } from "@tabler/icons-react";

export function TopBar({
  title,
  subtitle,
  onRefresh,
  live = true,
}: {
  title: string;
  subtitle?: string;
  onRefresh?: () => void;
  live?: boolean;
}) {
  return (
    <div className="flex items-center justify-between mb-6">
      {/* left: logo + title */}
      <div className="flex items-center gap-3">
        <div className="w-8 h-8 rounded-lg bg-sand-500 text-canvas flex items-center justify-center">
          <IconSend size={15} />
        </div>
        <div>
          <div className="text-base font-medium text-ink leading-none">{title}</div>
          {subtitle ? (
            <div className="text-xs text-faint mt-0.5">{subtitle}</div>
          ) : null}
        </div>
      </div>

      {/* right: live + refresh */}
      <div className="flex items-center gap-2">
        {live && (
          <span className="inline-flex items-center gap-1.5 bg-chip text-sand-700 text-[11px] px-2.5 py-1 rounded-full font-medium">
            <IconCircleFilled size={8} className="text-ok" />
            Pipeline live
          </span>
        )}
        {onRefresh && (
          <button
            onClick={onRefresh}
            className="inline-flex items-center gap-1.5 bg-chip text-sand-800 text-[12px] px-3 py-1.5 rounded-lg hover:bg-sand-300/70 transition-colors"
          >
            <IconRefresh size={13} />
            Refresh
          </button>
        )}
      </div>
    </div>
  );
}
