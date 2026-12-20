import { CopyOutlined } from "@ant-design/icons";
import { App, Button } from "antd";
import { useState } from "react";

import { useI18n } from "../i18n";

interface CopyButtonProps {
  value: string;
  label?: string;
  size?: "small" | "middle";
}

export function CopyButton({ value, label, size = "small" }: CopyButtonProps) {
  const { t } = useI18n();
  const { message } = App.useApp();
  const [copied, setCopied] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      void message.success(t("common.copied"));
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      void message.error(t("common.copyFailed"));
    }
  }

  return (
    <Button size={size} icon={<CopyOutlined />} onClick={() => void copy()}>
      {copied ? t("common.copied") : (label ?? t("common.copy"))}
    </Button>
  );
}
