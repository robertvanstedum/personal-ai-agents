#!/usr/bin/env node
/**
 * Run the actual German writing save handlers from german_schreiben.html.
 * Synthetic fetch answers only. No browser, host or live session.
 */
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const TEMPLATE = join(ROOT, "domains/german/templates/german_schreiben.html");

const FAILED = "Der Text wurde nicht gespeichert.";
const UNCERTAIN = "Der Text wurde nicht gespeichert. Prüfe die Liste, bevor du es erneut versuchst.";
const DRAFT = "mein Entwurf";
const CORRECTED = "meine Korrektur";

function extractWritingScript(html) {
  const start = html.indexOf("{% block scripts %}");
  const capture = html.indexOf("// ── Word capture");
  if (start < 0 || capture < 0) throw new Error("could not find writing script");
  const block = html.slice(start, capture);
  const open = block.indexOf("<script>");
  if (open < 0) throw new Error("could not find script tag");
  return block
    .slice(open + "<script>".length)
    .replace("{{ tagebuch_prompts | tojson }}", '["Was hast du heute gesehen?"]');
}

function node(id, extra = {}) {
  return {
    id,
    textContent: extra.textContent || "",
    innerText: extra.innerText || "",
    value: extra.value || "",
    disabled: extra.disabled || false,
    style: { display: extra.display || "", opacity: "0", transform: "" },
    dataset: extra.dataset || {},
    innerHTML: "",
    classList: { add() {}, remove() {}, contains() { return false; } },
    listeners: {},
    addEventListener(type, fn) {
      (this.listeners[type] ||= []).push(fn);
    },
    async click() {
      for (const fn of this.listeners.click || []) await fn();
    },
  };
}

function fakeResponse(spec) {
  if (spec.kind === "network") {
    return Promise.reject(new Error("failed to fetch"));
  }
  if (spec.kind === "malformed") {
    return Promise.resolve({
      ok: spec.ok,
      status: spec.status,
      json: async () => {
        throw new SyntaxError("Unexpected token");
      },
    });
  }
  return Promise.resolve({
    ok: spec.ok,
    status: spec.status,
    json: async () => spec.body,
  });
}

function harness(fetchSpec) {
  const elements = {
    "save-toast": node("save-toast"),
    "kontext-status": node("kontext-status"),
    "kontext-save": node("kontext-save", {
      dataset: { original: DRAFT, corrected: CORRECTED, notes: "[]" },
    }),
    "kontext-corrected": node("kontext-corrected", { innerText: CORRECTED }),
    "kontext-title": node("kontext-title", { textContent: "Artikel" }),
    "kontext-input": node("kontext-input", { value: DRAFT }),
    "kontext-original": node("kontext-original", { textContent: DRAFT }),
    "kontext-submit": node("kontext-submit"),
    "kontext-accept": node("kontext-accept"),
    "kontext-correction": node("kontext-correction"),
    "kontext-notes": node("kontext-notes"),
    "kontext-source": node("kontext-source"),
    "kontext-summary": node("kontext-summary"),
    "tagebuch-status": node("tagebuch-status"),
    "tagebuch-input": node("tagebuch-input", { value: DRAFT }),
    "tagebuch-submit": node("tagebuch-submit", {
      dataset: { original: DRAFT, corrected: CORRECTED, notes: "[]" },
    }),
    "tagebuch-corrected": node("tagebuch-corrected", { innerText: CORRECTED }),
    "tagebuch-korrigieren": node("tagebuch-korrigieren"),
    "tagebuch-correct": node("tagebuch-correct"),
    "tagebuch-accept": node("tagebuch-accept"),
    "tagebuch-correction": node("tagebuch-correction"),
    "tagebuch-notes": node("tagebuch-notes"),
    "tagebuch-prompt": node("tagebuch-prompt"),
    "tagebuch-next-prompt": node("tagebuch-next-prompt"),
  };
  elements["tagebuch-correct"].checked = true;
  elements["tagebuch-correct"].addEventListener = function (type, fn) {
    (this.listeners[type] ||= []).push(fn);
  };

  const scheduled = [];
  let reloads = 0;
  const context = {
    document: {
      body: { classList: { add() {} } },
      getElementById(id) {
        return elements[id] || null;
      },
      querySelector() { return null; },
      querySelectorAll() { return []; },
    },
    window: {
      addEventListener() {},
      location: { reload() { reloads += 1; } },
    },
    sessionStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
    fetch: () => fakeResponse(fetchSpec),
    setTimeout: (fn, ms) => {
      scheduled.push({ fn, ms });
      return scheduled.length;
    },
    JSON,
    console,
  };
  context.window.document = context.document;
  context.document.body = context.document.body;
  vm.runInNewContext(extractWritingScript(readFileSync(TEMPLATE, "utf8")), context);

  async function snapshot(mode) {
    if (mode === "kontext") {
      await elements["kontext-save"].click();
      return {
        mode,
        toast: elements["save-toast"].style.opacity,
        status: elements["kontext-status"].textContent,
        original: elements["kontext-original"].textContent,
        corrected: elements["kontext-corrected"].innerText,
        input: elements["kontext-input"].value,
        saveDisabled: elements["kontext-save"].disabled,
        reloadScheduled: scheduled.some((item) => item.ms === 1500 && String(item.fn).includes("reload")),
        reloads,
      };
    }
    await elements["tagebuch-submit"].click();
    return {
      mode,
      toast: elements["save-toast"].style.opacity,
      status: elements["tagebuch-status"].textContent,
      original: elements["tagebuch-input"].value,
      corrected: elements["tagebuch-corrected"].innerText,
      input: elements["tagebuch-input"].value,
      saveDisabled: elements["tagebuch-submit"].disabled,
      reloadScheduled: scheduled.some((item) => item.ms === 1500 && String(item.fn).includes("reload")),
      reloads,
    };
  }

  return { snapshot, elements };
}

const CASES = [
  {
    name: "http-500",
    spec: { kind: "json", ok: false, status: 500, body: { ok: false, error: "the text was not saved" } },
    expect: { saved: false, known: true },
  },
  {
    name: "http-200-ok-false",
    spec: { kind: "json", ok: true, status: 200, body: { ok: false, error: "the text was not saved" } },
    expect: { saved: false, known: true },
  },
  {
    name: "malformed-json",
    spec: { kind: "malformed", ok: true, status: 200 },
    expect: { saved: false, known: false },
  },
  {
    name: "network-failure",
    spec: { kind: "network" },
    expect: { saved: false, known: false },
  },
  {
    name: "success",
    spec: { kind: "json", ok: true, status: 200, body: { ok: true, id: "ws_ok" } },
    expect: { saved: true, known: true },
  },
];

const failures = [];
for (const mode of ["kontext", "tagebuch"]) {
  for (const testCase of CASES) {
    const { snapshot } = harness(testCase.spec);
    const got = await snapshot(mode);
    const label = `${mode}/${testCase.name}`;
    if (testCase.expect.saved) {
      if (got.toast !== "1") failures.push(`${label}: expected Gespeichert toast`);
      if (got.status) failures.push(`${label}: success must not show a failure status (${got.status})`);
      if (!got.reloadScheduled) failures.push(`${label}: expected reload`);
      if (!got.saveDisabled) failures.push(`${label}: save should disable after success`);
      if (mode === "tagebuch" && got.input !== "") failures.push(`${label}: diary should clear only after success`);
    } else {
      if (got.toast === "1") failures.push(`${label}: must not show Gespeichert`);
      const wanted = testCase.expect.known ? FAILED : UNCERTAIN;
      if (got.status !== wanted) failures.push(`${label}: status ${JSON.stringify(got.status)} want ${JSON.stringify(wanted)}`);
      if (got.reloadScheduled || got.reloads) failures.push(`${label}: must not reload`);
      if (got.saveDisabled) failures.push(`${label}: save must stay available`);
      if (mode === "kontext") {
        if (got.original !== DRAFT) failures.push(`${label}: original text was lost`);
        if (got.corrected !== CORRECTED) failures.push(`${label}: corrected text was lost`);
        if (got.input !== DRAFT) failures.push(`${label}: kontext draft was lost`);
      } else if (got.input !== DRAFT) {
        failures.push(`${label}: diary draft was cleared`);
      }
      if (got.corrected !== CORRECTED) failures.push(`${label}: corrected text was lost`);
    }
  }
}

if (failures.length) {
  console.error(failures.join("\n"));
  process.exit(1);
}
console.log("10 german writing save handler cases passed");
