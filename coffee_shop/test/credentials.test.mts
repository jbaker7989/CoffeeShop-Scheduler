import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

const app = new URL("../app/", import.meta.url).href;
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (context.parentURL?.startsWith(app)) {
      if (specifier.endsWith("/auth-session")) {
        return { url: "data:text/javascript,export const fetchGateway=(path)=>fetch(path)", shortCircuit: true };
      }
      if (specifier === "next/navigation") {
        return { url: "data:text/javascript,export const useRouter=()=>({refresh(){}})", shortCircuit: true };
      }
      if (specifier === "next/link") return nextResolve("next/link.js", context);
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
    if (url.startsWith(app) && url.endsWith(".tsx")) {
      const { outputText } = ts.transpileModule(readFileSync(new URL(url), "utf8"), {
        compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext },
      });
      return { format: "module", source: outputText, shortCircuit: true };
    }
    return nextLoad(url, context);
  },
});

const { default: ManagerCredentials } = await import("../app/(manager)/credentials/page.tsx");
const { default: MyCredentials } = await import("../app/(employee)/me/credentials/page.tsx");
const row = {
  id: "credential-a", employee_id: 11, credential_type: "food_protection",
  valid_from: "2027-01-01", valid_to: "2027-06-08", document_reference: "FPC-01",
  warning: "Action required: expires in 7 day(s)",
};

// spec: F77.ac8
test("manager looks up credentials, sees an add form and can open a linked expiry", async (t) => {
  const request = t.mock.method(globalThis, "fetch", async (path: string) => {
    if (path === "/employees") {
      return Response.json({ employees: [{ employee_id: 11, first_name: "Avery", last_name: "Test" }] });
    }
    if (path === "/credentials/expiring?within=30") {
      return Response.json({ credentials: [{ ...row, first_name: "Avery", last_name: "Test", days_until_expiry: 7 }] });
    }
    assert.equal(path, "/employees/11/credentials");
    return Response.json({ credentials: [row] });
  });
  const markup = renderToStaticMarkup(await ManagerCredentials({ searchParams: Promise.resolve({ employee: "11" }) }));
  assert.equal(request.mock.callCount(), 3);
  assert.match(markup, /FPC-01/);
  assert.match(markup, /Add credential/);
  assert.match(markup, /Expiring in the next 30 days/);
  assert.match(markup, /href="\/credentials\?employee=11"[^>]*>Avery Test/);
  assert.match(markup, /Action required: expires in 7 day\(s\)/);
});

// spec: F77.ac8
test("staff credential screen uses the own-record route and renders warnings read-only", async (t) => {
  t.mock.method(globalThis, "fetch", async (path: string) => {
    assert.equal(path, "/me/credentials");
    return Response.json({ credentials: [row] });
  });
  const markup = renderToStaticMarkup(await MyCredentials());
  assert.match(markup, /Food protection certificate/);
  assert.match(markup, /Action required: expires in 7 day\(s\)/);
  assert.doesNotMatch(markup, /<form|Add credential/);
});
