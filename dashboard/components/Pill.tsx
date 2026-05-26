import clsx from "clsx";
import type { ReactNode } from "react";
import { statusClass, tierClass } from "@/lib/format";

export function Pill({
  children,
  className,
}: {
  children: ReactNode;
  className?: string;
}) {
  return (
    <span className={clsx("pill", className)}>
      {children}
    </span>
  );
}

export function StatusPill({ status }: { status: string | null | undefined }) {
  return <Pill className={statusClass(status)}>{status ?? "—"}</Pill>;
}

export function TierPill({ tier }: { tier: string | null | undefined }) {
  return <Pill className={tierClass(tier)}>{tier ?? "?"}</Pill>;
}
