import { Tag } from "antd";
import type { ReactNode } from "react";

export type TagTone = "success" | "processing" | "warning" | "error" | "default" | "purple" | "cyan";

const COLOR_BY_TONE: Record<TagTone, string | undefined> = {
  success: "success",
  processing: "processing",
  warning: "warning",
  error: "error",
  default: undefined,
  purple: "purple",
  cyan: "cyan"
};

export function StatusTag({ tone, children }: { tone: TagTone; children: ReactNode }) {
  return <Tag color={COLOR_BY_TONE[tone]}>{children}</Tag>;
}
