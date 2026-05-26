"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import clsx from "clsx";

export interface TabItem {
  label: string;
  href: string;
}

export function TabRow({ tabs }: { tabs: TabItem[] }) {
  const pathname = usePathname();
  return (
    <div className="flex gap-1 mb-5">
      {tabs.map((t) => {
        const active = pathname === t.href || (t.href !== "/" && pathname?.startsWith(t.href));
        return (
          <Link
            key={t.href}
            href={t.href}
            className={clsx(
              "px-3.5 py-1.5 rounded-md text-[13px] transition-colors",
              active
                ? "bg-chip text-sand-800 font-medium"
                : "text-faint hover:text-sand-800 hover:bg-chip/50"
            )}
          >
            {t.label}
          </Link>
        );
      })}
    </div>
  );
}

export const DASHBOARD_TABS: TabItem[] = [
  { label: "Overview",     href: "/" },
  { label: "Applications", href: "/applications" },
  { label: "Outreach",     href: "/outreach" },
  { label: "LinkedIn",     href: "/linkedin" },
  { label: "Costs",        href: "/costs" },
];
