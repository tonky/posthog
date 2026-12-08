import path from "node:path";

export default async function* (source) {
  for await (const e of source) {
    if ((e.type !== "test:pass" && e.type !== "test:fail") || !e.data?.file) continue;
    if (e.data.details?.type === "suite" || e.data.skip || e.data.todo) continue;
    const rel = path.relative(process.cwd(), e.data.file).replaceAll("\\", "/");
    const mark = e.type === "test:pass" ? "✓" : "✘";
    const line = e.data.line ?? 1;
    const col = e.data.column ?? 1;
    const ms = Math.max(1, Math.round(e.data.details?.duration_ms ?? 1));
    yield `${mark} ${rel}:${line}:${col} › ${e.data.name} (${ms}ms)\n`;
  }
}
