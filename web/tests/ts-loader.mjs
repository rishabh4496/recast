import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { transformWithOxc } from "vite";

export async function resolve(specifier, context, nextResolve) {
  if (specifier.startsWith(".") && !/\.[cm]?[jt]sx?$/i.test(specifier)) {
    for (const extension of [".ts", ".tsx", ".js", ".jsx"]) {
      try {
        return await nextResolve(`${specifier}${extension}`, context);
      } catch (error) {
        if (error?.code !== "ERR_MODULE_NOT_FOUND") throw error;
      }
    }
  }
  return nextResolve(specifier, context);
}

export async function load(url, context, nextLoad) {
  if (url.endsWith(".ts") || url.endsWith(".tsx")) {
    const source = await readFile(fileURLToPath(url), "utf8");
    const transformed = await transformWithOxc(source, fileURLToPath(url), { target: "es2022" });
    return {
      format: "module",
      shortCircuit: true,
      source: transformed.code,
    };
  }
  if (url.endsWith(".css")) {
    return { format: "module", shortCircuit: true, source: "" };
  }
  return nextLoad(url, context);
}
