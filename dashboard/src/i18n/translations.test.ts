import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import { resources, type TranslationKey } from "./translations";

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((entry) => {
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) {
      return walk(full);
    }
    return [full];
  });
}

describe("dashboard translations", () => {
  it("keeps zh-CN resources complete with the English key set", () => {
    const englishKeys = Object.keys(resources.en) as TranslationKey[];
    const chineseKeys = Object.keys(resources["zh-CN"]);
    expect(chineseKeys).toHaveLength(englishKeys.length);
    englishKeys.forEach((key) => {
      expect(resources["zh-CN"][key]).toBeTruthy();
      expect(resources.en[key]).toBeTruthy();
    });
  });

  it("defines every literal translation key used by the console", () => {
    const srcDir = join(__dirname, "..");
    const files = walk(srcDir).filter(
      (file) =>
        (file.endsWith(".ts") || file.endsWith(".tsx")) &&
        !file.endsWith(".test.ts") &&
        !file.endsWith("translations.ts")
    );
    const pattern = /(?<![A-Za-z0-9_])t\("([A-Za-z0-9_.]+)"/g;
    const missing: string[] = [];
    for (const file of files) {
      const content = readFileSync(file, "utf-8");
      for (const match of content.matchAll(pattern)) {
        const key = match[1] as TranslationKey;
        if (!(key in resources.en)) {
          missing.push(`${file}: ${key}`);
        }
      }
    }
    expect(missing).toEqual([]);
  });
});
