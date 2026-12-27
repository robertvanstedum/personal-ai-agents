#!/usr/bin/env node
/**
 * Run the actual German and Portuguese writing save handlers from the pages.
 * Synthetic fetch answers only. No browser, host or live session.
 */
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");

const DRAFT = "mein Entwurf";
const CORRECTED = "meine Korrektur";

const MESSAGES = {
  de: {
    failed: "Der Text wurde nicht gespeichert.",
    uncertain: "Speicherung nicht bestätigt. Prüfe die Liste, bevor du es erneut versuchst.",
    savedWord: "Gespeichert",
  },
  pt: {
    failed: "O texto não foi salvo.",
    uncertain: "Não foi possível confirmar se o texto foi salvo. Confira a lista antes de tentar de novo.",
    savedWord: "Salvo",
  },
};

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
    checked: extra.checked || false,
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
    closest() { return null; },
    getBoundingClientRect() { return { left: 0, bottom: 0, top: 0, right: 0 }; },
    appendChild() {},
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

function idsFor(lang) {
  const diary = lang === "de" ? "tagebuch" : "diario";
  return {
    diary,
    saveDiary: `${diary}-submit`,
    inputDiary: `${diary}-input`,
    statusDiary: `${diary}-status`,
    correctedDiary: `${diary}-corrected`,
    correctBox: `${diary}-correct`,
    korrigieren: `${diary}-korrigieren`,
    prompt: `${diary}-prompt`,
    nextPrompt: `${diary}-next-prompt`,
  };
}

function harness(lang, fetchSpec) {
  const names = idsFor(lang);
  const elements = {};
  function ensure(id, extra) {
    if (!elements[id]) elements[id] = node(id, extra);
    return elements[id];
  }
  ensure("save-toast");
  ensure("kontext-status");
  ensure("kontext-save", { dataset: { original: DRAFT, corrected: CORRECTED, notes: "[]" } });
  ensure("kontext-corrected", { innerText: CORRECTED });
  ensure("kontext-title", { textContent: "Artikel" });
  ensure("kontext-input", { value: DRAFT });
  ensure("kontext-original", { textContent: DRAFT });
  ensure("kontext-submit");
  ensure("kontext-accept");
  ensure("kontext-correction");
  ensure("kontext-notes");
  ensure("kontext-source");
  ensure("kontext-summary");
  ensure(names.saveDiary, { dataset: { original: DRAFT, corrected: CORRECTED, notes: "[]" } });
  ensure(names.inputDiary, { value: DRAFT });
  ensure(names.statusDiary);
  ensure(names.correctedDiary, { innerText: CORRECTED });
  ensure(names.correctBox, { checked: true });
  ensure(names.korrigieren);
  ensure(names.prompt);
  ensure(names.nextPrompt);
  ensure(`${names.diary}-accept`);
  ensure(`${names.diary}-correction`);
  ensure(`${names.diary}-notes`);

  const scheduled = [];
  let reloads = 0;
  const context = {
    document: {
      body: {
        classList: { add() {} },
        appendChild() {},
      },
      getElementById(id) {
        return ensure(id);
      },
      querySelector() { return null; },
      querySelectorAll() { return []; },
      createElement(tag) { return node(tag); },
      addEventListener() {},
    },
    window: {
      addEventListener() {},
      location: { reload() { reloads += 1; } },
      innerWidth: 800,
      innerHeight: 600,
      scrollY: 0,
    },
    sessionStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
    fetch: () => fakeResponse(fetchSpec),
    setTimeout: (fn, ms) => {
      scheduled.push({ fn, ms });
      return scheduled.length;
    },
    Math,
    JSON,
    console,
  };
  context.window.document = context.document;
  const template = lang === "de"
    ? join(ROOT, "domains/german/templates/german_schreiben.html")
    : join(ROOT, "domains/portuguese/templates/portuguese_escrita.html");
  vm.runInNewContext(extractWritingScript(readFileSync(template, "utf8")), context);

  async function snapshot(mode) {
    const diary = mode !== "kontext";
    const button = diary ? elements[names.saveDiary] : elements["kontext-save"];
    await button.click();
    return {
      mode,
      toast: elements["save-toast"].style.opacity,
      status: diary ? elements[names.statusDiary].textContent : elements["kontext-status"].textContent,
      original: diary ? elements[names.inputDiary].value : elements["kontext-original"].textContent,
      corrected: diary ? elements[names.correctedDiary].innerText : elements["kontext-corrected"].innerText,
      input: diary ? elements[names.inputDiary].value : elements["kontext-input"].value,
      saveDisabled: button.disabled,
      reloadScheduled: scheduled.some((item) => item.ms === 1500 && String(item.fn).includes("reload")),
      reloads,
    };
  }

  return { snapshot };
}

const CASES = [
  {
    name: "http-500-ok-false",
    spec: { kind: "json", ok: false, status: 500, body: { ok: false, error: "the text was not saved" } },
    expect: { saved: false, known: true },
  },
  {
    name: "http-200-ok-false",
    spec: { kind: "json", ok: true, status: 200, body: { ok: false, error: "the text was not saved" } },
    expect: { saved: false, known: true },
  },
  {
    name: "unreadable-200",
    spec: { kind: "malformed", ok: true, status: 200 },
    expect: { saved: false, known: false },
  },
  {
    name: "unreadable-504",
    spec: { kind: "malformed", ok: false, status: 504 },
    expect: { saved: false, known: false },
  },
  {
    name: "portal-readable-504",
    spec: {
      kind: "json",
      ok: false,
      status: 504,
      body: { error: "timeout", message: "upstream timed out", reply: "" },
    },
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

const TUTORS = [
  { lang: "de", modes: ["kontext", "tagebuch"] },
  { lang: "pt", modes: ["kontext", "diario"] },
];

const failures = [];
let passed = 0;
for (const tutor of TUTORS) {
  const copy = MESSAGES[tutor.lang];
  for (const mode of tutor.modes) {
    for (const testCase of CASES) {
      const { snapshot } = harness(tutor.lang, testCase.spec);
      const got = await snapshot(mode);
      const label = `${tutor.lang}/${mode}/${testCase.name}`;
      if (testCase.expect.saved) {
        if (got.toast !== "1") failures.push(`${label}: expected ${copy.savedWord} toast`);
        if (got.status) failures.push(`${label}: success must not show a failure status (${got.status})`);
        if (!got.reloadScheduled) failures.push(`${label}: expected reload`);
        if (!got.saveDisabled) failures.push(`${label}: save should disable after success`);
        if (mode !== "kontext" && got.input !== "") failures.push(`${label}: diary should clear only after success`);
      } else {
        if (got.toast === "1") failures.push(`${label}: must not show ${copy.savedWord}`);
        const wanted = testCase.expect.known ? copy.failed : copy.uncertain;
        if (got.status !== wanted) {
          failures.push(`${label}: status ${JSON.stringify(got.status)} want ${JSON.stringify(wanted)}`);
        }
        if (got.reloadScheduled || got.reloads) failures.push(`${label}: must not reload`);
        if (got.saveDisabled) failures.push(`${label}: save must stay available`);
        if (mode === "kontext") {
          if (got.original !== DRAFT) failures.push(`${label}: original text was lost`);
          if (got.input !== DRAFT) failures.push(`${label}: kontext draft was lost`);
        } else if (got.input !== DRAFT) {
          failures.push(`${label}: diary draft was cleared`);
        }
        if (got.corrected !== CORRECTED) failures.push(`${label}: corrected text was lost`);
      }
      passed += 1;
    }
  }
}

if (failures.length) {
  console.error(failures.join("\n"));
  process.exit(1);
}
console.log(`${passed} writing save handler cases passed`);
