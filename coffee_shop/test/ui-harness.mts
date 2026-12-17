// Shared, non-test support for client-component behavior tests (CS-115/CS-116).
// It transpiles app TSX, and gives app modules a React whose hooks can be driven
// by a tiny single-component runtime: state persists across renders, effects run
// after render when deps change, and cleanups run on dependency change/unmount.
// Outside an active render, app modules use the real React hooks, so a returned
// tree can still be server-rendered with renderToStaticMarkup.
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { isValidElement, type ReactElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

type Runtime = {
  useState(initial: unknown): [unknown, (value: unknown) => void];
  useRef(initial: unknown): { current: unknown };
  useEffect(effect: () => void | (() => void), deps?: unknown[]): void;
};
type Globals = typeof globalThis & {
  __uiHooks?: Runtime; __uiPathname?: string; __uiRouter?: { refresh(): void };
};
const runtime = globalThis as Globals;

const app = new URL("../app/", import.meta.url).href;
const reactURL = import.meta.resolve("react");
const reactShim = `import * as R from ${JSON.stringify(reactURL)};
export * from ${JSON.stringify(reactURL)};
export default R.default ?? R;
const h = () => globalThis.__uiHooks;
export function useState(i) { const x = h(); return x ? x.useState(i) : R.useState(i); }
export function useRef(i) { const x = h(); return x ? x.useRef(i) : R.useRef(i); }
export function useEffect(f, d) { const x = h(); return x ? x.useEffect(f, d) : R.useEffect(f, d); }`;
const navigationShim = `export const usePathname = () => globalThis.__uiPathname ?? "/";
export const useRouter = () => globalThis.__uiRouter ?? { refresh() {} };`;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (context.parentURL?.startsWith(app)) {
      if (specifier === "react") {
        return { url: `data:text/javascript,${encodeURIComponent(reactShim)}`, shortCircuit: true };
      }
      if (specifier === "next/navigation") {
        return { url: `data:text/javascript,${encodeURIComponent(navigationShim)}`, shortCircuit: true };
      }
      if (specifier.startsWith(".")) {
        for (const extension of [".ts", ".tsx"]) {
          const candidate = new URL(specifier + extension, context.parentURL);
          if (existsSync(candidate)) return nextResolve(candidate.href, context);
        }
      }
    }
    return nextResolve(specifier, context);
  },
  load(url, context, nextLoad) {
    if (url.startsWith(app) && (url.endsWith(".tsx") || url.endsWith(".ts"))) {
      const { outputText } = ts.transpileModule(readFileSync(new URL(url), "utf8"), {
        compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
      });
      return { format: "module", source: outputText, shortCircuit: true };
    }
    return nextLoad(url, context);
  },
});

export function setPathname(path: string | undefined) {
  runtime.__uiPathname = path;
}

export function setRouter(router: { refresh(): void } | undefined) {
  runtime.__uiRouter = router;
}

export async function flush() {
  for (let i = 0; i < 10; i++) await new Promise((resolve) => setImmediate(resolve));
}

type Element = ReactElement<Record<string, unknown>>;

export function elements(node: ReactNode): Element[] {
  if (Array.isArray(node)) return node.flatMap(elements);
  if (!isValidElement<Record<string, unknown>>(node)) return [];
  return [node, ...elements(node.props.children as ReactNode)];
}

export function text(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(text).join("");
  if (isValidElement<{ children?: ReactNode }>(node)) return text(node.props.children);
  return "";
}

// Mount one component. Hooks of this component are driven by the runtime; child
// components in the returned tree are not executed until markup() renders them.
export function mount<P extends object>(component: (props: P) => ReactNode, initialProps: P) {
  let props = initialProps;
  const slots: unknown[] = [];
  const effects = new Map<number, { deps?: unknown[]; cleanup?: void | (() => void) }>();
  let index = 0;
  let queued: { slot: number; effect: () => void | (() => void); deps?: unknown[] }[] = [];
  let mounted = true;
  const hooks: Runtime = {
    useState(initial) {
      const slot = index++;
      if (!(slot in slots)) slots[slot] = typeof initial === "function" ? (initial as () => unknown)() : initial;
      return [slots[slot], (value) => {
        if (!mounted) return;
        slots[slot] = typeof value === "function" ? (value as (old: unknown) => unknown)(slots[slot]) : value;
      }];
    },
    useRef(initial) {
      const slot = index++;
      if (!(slot in slots)) slots[slot] = { current: initial };
      return slots[slot] as { current: unknown };
    },
    useEffect(effect, deps) {
      const slot = index++;
      const previous = effects.get(slot);
      if (!previous || !deps || !previous.deps || deps.length !== previous.deps.length
        || deps.some((value, i) => !Object.is(value, previous.deps![i]))) {
        queued.push({ slot, effect, deps });
      }
    },
  };
  function render(): ReactNode {
    index = 0;
    runtime.__uiHooks = hooks;
    let tree: ReactNode;
    try {
      tree = component(props);
    } finally {
      delete runtime.__uiHooks;
    }
    const run = queued;
    queued = [];
    for (const { slot, effect, deps } of run) {
      const previous = effects.get(slot);
      if (typeof previous?.cleanup === "function") previous.cleanup();
      effects.set(slot, { deps, cleanup: effect() });
    }
    return tree;
  }
  render();
  return {
    render,
    markup: () => renderToStaticMarkup(render() as ReactElement),
    setProps(next: P) { props = next; return render(); },
    find(predicate: (element: Element) => boolean) { return elements(render()).find(predicate); },
    button(label: string | RegExp) {
      const found = elements(render()).find((element) => element.type === "button"
        && (typeof label === "string" ? text(element.props.children as ReactNode) === label
          : label.test(text(element.props.children as ReactNode))));
      if (!found) throw new Error(`Missing button ${label}`);
      return found.props as { onClick: () => unknown; disabled?: boolean; type?: string };
    },
    unmount() {
      for (const { cleanup } of effects.values()) if (typeof cleanup === "function") cleanup();
      mounted = false;
    },
  };
}

// A fetch double that routes by URL path and records every call.
export type Call = { url: string; init?: RequestInit };
export function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}
