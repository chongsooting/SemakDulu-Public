
const $ = id => document.getElementById(id);
const content = $("content");
const dialog = $("sign-in");
const login = $("login");
const base = document.querySelector('meta[name="semak-api-base"]').content.replace(/\/$/, "");
let user;
let revision = 0;
let busy = false;
let snapshotTimer;

async function api(path, body, format = "json") {
  const options = { credentials: "include", cache: "no-store" };
  if (body !== undefined) {
    options.method = "POST";
    if (body !== null) {
      options.headers = { "Content-Type": "application/json" };
      options.body = JSON.stringify(body);
    }
  }
  const response = await fetch(base + "/api/" + path, options);
  if (format === "csv" && response.ok && response.headers.get("Content-Type")?.includes("text/csv")) {
    return response.blob();
  }
  const result = await response.json().catch(() => null);
  if (!response.ok || result?.success !== true || format === "csv") {
    const error = new Error(result?.error?.message || (response.status === 401
      ? "Sign in to continue." : "SemakDulu could not complete this request. Please try again."));
    error.status = response.status;
    throw error;
  }
  if (format === "analysis") {
    return { ...result.data, readerMode: response.headers.get("X-Reader-Mode") };
  }
  return result.data;
}

function el(tag, value, className) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  if (className) node.className = className;
  return node;
}

function button(label, action) {
  const node = el("button", label);
  node.type = "button";
  node.onclick = action;
  return node;
}

function link(label, route) {
  const node = el("a", label, "button secondary");
  node.href = "#" + route;
  return node;
}

const roles = { CLERK: "Accounts clerk", OWNER: "Business owner" };
const labels = {
  ELIGIBLE: "Verified · ready to pay", HELD: "Payment on hold", REVIEW_REQUIRED: "Needs review",
  PENDING_VERIFICATION: "Callback needed", VERIFIED: "Awaiting owner approval",
  APPROVED: "Change approved", REJECTED: "Change rejected", SUPERSEDED: "Replaced",
  MATCH: "Matches", CONFLICT: "Details differ", UNAVAILABLE: "Unavailable", INVALID: "Invalid"
};
const holds = new Set(["HELD", "REVIEW_REQUIRED", "PENDING_VERIFICATION", "REJECTED", "CONFLICT", "INVALID"]);
const readable = value => labels[value] ?? String(value ?? "Unavailable");
const badge = value => el("span", readable(value),
  "badge" + (value === "ELIGIBLE" ? " safe" : holds.has(value) ? " hold" : ""));
const money = (minor, currency = "MYR") => Number.isSafeInteger(minor)
  ? new Intl.NumberFormat("en-MY", { style: "currency", currency }).format(minor / 100)
  : "Unavailable";
const supplier = row => row.vendor_name ?? row.supplier_name ?? row.vendor_id ?? "Unavailable";
const mask = value => typeof value === "string" && value.length > 4 ? "•••• " + value.slice(-4) : "Unavailable";
const field = (row, key) => row[key] ?? "Unavailable";
const idPath = id => encodeURIComponent(id);

function rows(data, key) {
  const list = Array.isArray(data) ? data : data?.[key];
  if (!Array.isArray(list)) throw new Error("The server returned an unexpected list format.");
  return list;
}

function table(items, columns, empty) {
  const container = el("div", undefined, "card scroll");
  if (!items.length) {
    container.append(el("p", empty, "muted"));
    return container;
  }
  const table = el("table");
  const head = table.createTHead().insertRow();
  for (const [name] of columns) {
    const cell = el("th", name);
    cell.scope = "col";
    head.append(cell);
  }
  const body = table.createTBody();
  for (const item of items) {
    const row = body.insertRow();
    for (const [, render] of columns) {
      const value = render(item);
      const cell = row.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value;
    }
  }
  container.append(table);
  return container;
}

function details(fields) {
  const list = el("dl");
  for (const [label, value] of fields) list.append(el("dt", label), el("dd", value ?? "Unavailable"));
  return list;
}

function heading(title, description) {
  content.append(el("h1", title), el("p", description, "intro"));
}

function hero() {
  const banner = el("section", undefined, "hero");
  const copy = el("div", undefined, "hero-copy");
  const title = el("h1");
  title.append("Verify before ", el("br"), "you pay.");
  copy.append(title, el("p", "Check supplier invoices, verify bank account changes, and prepare approved payments.", "intro"),
    button("Sign in", openSignIn));
  banner.append(copy);
  content.append(banner);
}

function dashboard(data) {
  const header = el("header", undefined, "overview-header");
  const title = el("div");
  title.append(el("h1", "Payment overview"), el("p", "See what you can pay and which supplier payments need attention.", "intro"));
  header.append(title, link("Bank account changes", "changes"));
  content.append(header);
  if (Number.isInteger(data.held_count) && data.held_count > 0) {
    const alert = el("aside", undefined, "review-banner");
    const copy = el("div");
    const subject = data.held_count === 1 ? "1 invoice needs attention" : data.held_count + " invoices need attention";
    copy.append(el("h2", subject), el("p", "Held invoices stay out of approved payment instructions and bulk exports."));
    alert.append(copy, link("Review held invoices", "held"));
    content.append(alert);
  }
  const grid = el("div", undefined, "metrics");
  for (const [label, total, count, tone, symbol, action, route] of [
    ["Total outstanding", "total_amount_minor", "total_invoices", "", "▤", "View invoices", "invoices"],
    ["Ready to pay", "eligible_amount_minor", "eligible_count", "safe", "✓", "Approved payments", "payments"],
    ["On hold or under review", "held_amount_minor", "held_count", "hold", "!", "Review held invoices", "held"]
  ]) {
    const card = el("article", undefined, "card metric " + tone);
    const invoices = data[count];
    const icon = el("span", symbol, "metric-icon");
    icon.setAttribute("aria-hidden", "true");
    card.append(icon, el("h2", label), el("strong", money(data[total], data.currency), "amount"),
      el("p", Number.isInteger(invoices) ? invoices + (invoices === 1 ? " invoice" : " invoices") : "Count unavailable", "muted"),
      link(action, route));
    grid.append(card);
  }
  content.append(grid);
  if (user?.role === "OWNER") {
    const actions = el("div", undefined, "actions");
    for (const [scenario, label] of [["fraud", "Start fraud demo"], ["legitimate", "Start legitimate demo"]]) {
      const reset = button(label, () => {
        if (window.confirm("Replace the current synthetic demo with this scenario?")) {
          run(reset, () => api("demo/reset?scenario=" + scenario, null), "Demo scenario loaded.");
        }
      });
      reset.classList.add("secondary");
      actions.append(reset);
    }
    content.append(actions);
  }
}

function notice(message = "", tone = "warning") {
  $("notice").textContent = message;
  $("notice").dataset.tone = tone;
  $("notice").hidden = !message;
}

async function run(control, action, message) {
  if (busy) return;
  busy = true;
  control.disabled = true;
  notice();
  try {
    await action();
    if (message) {
      await load();
      if (user) notice(message, "success");
    }
  } catch (error) {
    if (error.status === 401) {
      setUser(null);
      await load();
    }
    notice(error.message);
  } finally {
    busy = false;
    control.disabled = false;
  }
}

function mailbox(items) {
  heading("Supplier emails", "Check simulated supplier emails for bank account changes.");
  if (!items.length) content.append(el("p", "No supplier emails.", "card muted"));
  for (const row of items) {
    const card = el("article", undefined, "card");
    const top = el("div", undefined, "section-head");
    const expand = el("details");
    expand.append(el("summary", "Read email"), details([["Reply-to address", row.reply_to], ["Message", row.body]]));
    const resultPanel = el("section", undefined, "reader-result");
    resultPanel.setAttribute("aria-live", "polite");
    const analyze = button("Check email", () => run(analyze, async () => {
      resultPanel.replaceChildren(el("p", "Checking supplier email…", "muted loading"));
      try {
        const result = await api("emails/" + idPath(row.id) + "/analyze", null, "analysis");
        const modes = { live: "Live AI", controlled: "Controlled demo", replay: "Replay", injected: "Test Reader" };
        resultPanel.replaceChildren(el("h2", "AI Reader result"), details([
          ["Reader mode", modes[result.readerMode]],
          ["Reader status", readable(result.reader_status)],
          ["Payment status", readable(result.payment_eligibility)],
          ["Reason for review", result.change?.reason]
        ]));
        if (result.change?.id) resultPanel.append(link("Review change request", "changes/" + idPath(result.change.id)));
      } catch (error) {
        resultPanel.replaceChildren();
        if (error.status !== 401) resultPanel.append(link("Check held payments", "held"));
        throw error;
      }
    }));
    top.append(el("h2", row.subject ?? "Email"), analyze);
    card.append(top, el("p", row.sender ?? "Sender unavailable", "muted"), expand, resultPanel);
    content.append(card);
  }
}

function callbackForm(row, contact, path) {
  const form = el("form", undefined, "card");
  form.append(el("h2", "Record the supplier callback"),
    el("p", "Call the trusted number saved in the supplier record. Confirm the complete bank details directly with the supplier.", "intro"),
    details([["Trusted phone number", contact.phone]]));
  const outcomeLabel = el("label", "What did the supplier say?");
  const outcome = el("select");
  outcome.name = "outcome";
  for (const [code, label] of [
    ["INCONCLUSIVE", "Could not confirm"], ["CONFIRMED", "Confirmed the new account"], ["DENIED", "Denied the change"]
  ]) {
    const option = el("option", label);
    option.value = code;
    outcome.append(option);
  }
  outcomeLabel.append(outcome);
  form.append(outcomeLabel);
  const fields = el("div");
  for (const [label, name] of [
    ["Account number confirmed by supplier", "confirmed_account"], ["Bank confirmed by supplier (bank ID)", "confirmed_bank_id"]
  ]) {
    const wrapper = el("label", label);
    const input = el("input");
    input.name = name;
    input.required = true;
    input.autocomplete = "off";
    wrapper.append(input);
    fields.append(wrapper);
  }
  const sync = () => {
    fields.hidden = outcome.value !== "CONFIRMED";
    for (const input of fields.querySelectorAll("input")) input.disabled = fields.hidden;
  };
  outcome.onchange = sync;
  sync();
  const submit = el("button", "Save callback result");
  const actions = el("div", undefined, "actions");
  actions.append(submit);
  form.append(fields, actions);
  form.onsubmit = event => {
    event.preventDefault();
    const payload = Object.fromEntries(new FormData(form));
    run(submit, () => api(path + "/verify", {
      confirmed_account: null, confirmed_bank_id: null,
      ...payload, request_version: row.version, contact_id: contact.id, contact_version: contact.version
    }), "Callback result saved.");
  };
  return form;
}

function changeDetail(data, path, vendorOnFile) {
  const row = data.change_request ?? data.change ?? data;
  const contact = data.trusted_contact ?? row.trusted_contact;
  heading("Bank account change", "Review the supplier’s request and record the next step.");
  const card = el("article", undefined, "card");
  const top = el("div", undefined, "section-head");
  top.append(el("h2", vendorOnFile?.name ?? supplier(row)), badge(row.status));
  const evidence = data.invoice_evidence ?? row.invoice_evidence;
  const evidenceStatus = evidence?.evidence_status ?? evidence?.comparison;
  card.append(top, details([["Reason for review", row.reason]]), el("h3", "Account comparison"), details([
    ["Vendor master verified account", data.vendor_master?.account ?? vendorOnFile?.account_masked],
    ["Vendor master verified bank", data.vendor_master?.bank_id ?? vendorOnFile?.bank_id],
    ["Incoming email proposed account", row.proposed_account],
    ["Incoming email proposed bank", row.proposed_bank_id],
    ["Simulated MyInvois invoice account", evidence?.account],
    ["Simulated MyInvois comparison", evidenceStatus == null ? "Unavailable · API did not provide a status" : readable(evidenceStatus)]
  ]), link("Back to bank account changes", "changes"));
  content.append(card);
  if (row.status === "PENDING_VERIFICATION" && row.version != null) {
    if (user?.role !== "CLERK") {
      content.append(el("p", "An accounts clerk must record the supplier callback.", "card"));
    } else if (contact?.phone && contact.id != null && contact.version != null && contact.eligible !== false) {
      content.append(callbackForm(row, contact, path));
    } else {
      content.append(el("p", "A trusted callback number is unavailable for this request.", "card"));
    }
  }
  if (row.status === "VERIFIED") {
    const verifier = (data.verification ?? row.verification)?.verifier_id ?? row.verifier_id;
    const approval = el("article", undefined, "card");
    approval.append(el("h2", "Owner approval"),
      el("p", "A different business owner must approve this change after the callback.", "intro"));
    if (user?.role === "OWNER" && row.version != null && (verifier == null || String(verifier) !== String(user.id))) {
      const approve = button("Approve bank account change", () => run(approve,
        () => api(path + "/approve", { request_version: row.version }), "Approval saved. Check Approved payments for the current list."));
      approval.append(approve);
    }
    content.append(approval);
  }
}

async function exportPayments() {
  const file = await api("payments/export", undefined, "csv");
  const url = URL.createObjectURL(file);
  const anchor = el("a");
  anchor.href = url;
  anchor.download = "semakdulu-approved-payments.csv";
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const amount = row => money(row.amount_minor, row.currency);
const invoiceColumns = [
  ["Invoice", row => field(row, "id")], ["Supplier", supplier], ["Amount", amount],
  ["Payment status", row => badge(row.eligibility ?? row.payment_status ?? row.status)]
];

function auditEvidence(row) {
  const panel = el("details");
  panel.append(el("summary", "View event"), details([
    ["Previous hash", row.previous_hash], ["Event hash", row.event_hash],
    ["Recorded details", row.details == null ? null : JSON.stringify(row.details, null, 2)]
  ]));
  return panel;
}

const views = {
  invoices: ["Invoices", "Check the current payment status of outstanding supplier invoices.", "invoices", invoiceColumns, "No outstanding invoices."],
  held: ["Held payments", "Review invoices the server marked as held or under review.", "invoices", invoiceColumns, "No invoices are on hold or under review."],
  changes: ["Bank account changes", "Review requests, record supplier callbacks and get owner approval.", "changes", [
    ["Supplier", supplier], ["Reason for review", row => field(row, "reason")],
    ["Request status", row => badge(row.status)], ["Action", row => link("Open request", "changes/" + idPath(row.id))]
  ], "No bank account changes to review."],
  vendors: ["Suppliers", "Find the bank details currently on file for each supplier.", "vendors", [
    ["Supplier", row => field(row, "name")], ["Verified bank", row => field(row, "bank_id")],
    ["Verified account", row => row.account_masked ?? mask(row.verified_account)]
  ], "No suppliers available."],
  payments: ["Approved payments", "Use the latest list for manual payments or download the bulk payment CSV. A downloaded file reflects approval status at the time of export.", "payments", [
    ["Invoice", row => row.invoice_id ?? field(row, "id")], ["Supplier", supplier], ["Amount", amount],
    ["Bank", row => row.bank_id ?? field(row, "verified_bank_id")],
    ["Account number", row => row.account ?? row.verified_account ?? "Unavailable"],
    ["Payment status", () => badge("ELIGIBLE")]
  ], "No approved payments are ready."],
  audit: ["Activity log", "Inspect recorded actions and their audit-chain entries.", "events", [
    ["Time (Malaysia)", row => Number.isNaN(Date.parse(row.timestamp)) ? "Unavailable" :
      new Intl.DateTimeFormat("en-MY", { dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Kuala_Lumpur" }).format(new Date(row.timestamp))],
    ["Action", row => String(row.action ?? "Unavailable").replaceAll("_", " ")],
    ["Account", row => row.actor_name ?? field(row, "actor_id")], ["Record", row => field(row, "entity_id")],
    ["Evidence", auditEvidence]
  ], "No activity recorded."]
};

function setUser(next) {
  user = next;
  $("identity").textContent = user ? [user.name ?? user.id, roles[user.role]].filter(Boolean).join(" · ") : "Signed out";
  $("account").textContent = user ? "Switch account" : "Sign in";
}

function route() {
  const value = location.hash.slice(1) || "dashboard";
  if (/^changes\/(?:[A-Za-z0-9_-]|%[0-9A-Fa-f]{2})+$/.test(value)) return value;
  return ["dashboard", "emails", ...Object.keys(views)].includes(value) ? value : "dashboard";
}

function watchPaymentSnapshot(id, panel, request) {
  const check = async () => {
    if (request !== revision) return;
    if (!document.hidden) {
      try {
        const snapshot = await api("payments/manual?output_id=" + idPath(id));
        if (snapshot.status !== "CURRENT") throw new Error("STALE_OUTPUT");
      } catch (error) {
        if (request !== revision) return;
        if (error.status === 401) {
          setUser(null);
          await load();
        } else {
          panel.replaceChildren(el("p", "This payment snapshot could not be confirmed as current. Refresh the payment list before using it.", "card"));
        }
        return;
      }
    }
    if (request === revision) snapshotTimer = setTimeout(check, 15000);
  };
  snapshotTimer = setTimeout(check, 15000);
}

async function load() {
  clearTimeout(snapshotTimer);
  const request = ++revision;
  const path = route();
  const page = path.split("/")[0];
  for (const item of document.querySelectorAll("nav a")) {
    if (item.hash === "#" + page) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  }
  content.replaceChildren();
  if (!user) {
    content.setAttribute("aria-busy", "false");
    hero();
    return;
  }
  content.setAttribute("aria-busy", "true");
  content.append(el("p", "Loading workspace…", "card muted loading"));
  try {
    const apiPath = { payments: "payments/manual", held: "invoices" }[path] ?? path;
    const [data, vendorData] = await Promise.all([
      api(apiPath),
      path !== page ? api("vendors").catch(() => null) : null
    ]);
    if (request !== revision) return;
    content.replaceChildren();
    if (path === "dashboard") dashboard(data);
    else if (path === "emails") mailbox(rows(data, "emails"));
    else if (path !== page) {
      const change = data.change_request ?? data.change ?? data;
      const vendors = Array.isArray(vendorData) ? vendorData : vendorData?.vendors;
      const vendor = Array.isArray(vendors) ? vendors.find(item => item.id === change.vendor_id) : undefined;
      changeDetail(data, path, vendor);
    }
    else {
      const [title, description, key, columns, empty] = views[page];
      heading(title, description);
      if (page === "payments") {
        const actions = el("div", undefined, "section-head");
        const download = button("Download bulk payment CSV", () => run(download, exportPayments));
        const refresh = button("Refresh payment list", load);
        refresh.classList.add("secondary");
        const controls = el("div", undefined, "actions");
        controls.append(refresh, download);
        actions.append(el("h2", "Manual payment instructions"), controls);
        content.append(actions);
        if (data.output_id) content.append(el("p", "Snapshot " + data.output_id, "muted snapshot"));
        if (data.status === "STALE") {
          content.append(el("p", "This payment list is stale. Refresh to get current instructions.", "card"));
          return;
        }
      }
      const items = rows(data, key);
      const visible = page === "held" ? items.filter(row => ["HELD", "REVIEW_REQUIRED"].includes(row.eligibility)) : items;
      const list = table(visible, columns, empty);
      if (page === "payments" && data.output_id) {
        const panel = el("div");
        panel.append(list);
        content.append(panel);
        watchPaymentSnapshot(data.output_id, panel, request);
      } else {
        content.append(list);
      }
      if (page === "changes" && Array.isArray(data.holds)) {
        content.append(el("h2", "Recorded holds", "subheading"), table(data.holds, [
          ["Supplier", supplier], ["Reason", row => field(row, "reason")], ["State", row => badge(row.state)]
        ], "No holds recorded."));
      }
    }
  } catch (error) {
    if (request !== revision) return;
    if (error.status === 401) {
      setUser(null);
      load();
    } else {
      content.replaceChildren(el("h1", "Could not load this page"),
        el("p", error.message, "intro"), button("Try again", load));
    }
  } finally {
    if (request === revision) content.setAttribute("aria-busy", "false");
  }
}

function openSignIn() {
  if (busy || dialog.open) return;
  login.reset();
  $("sign-in-title").textContent = user ? "Switch account" : "Sign in";
  $("logout").hidden = !user;
  $("login-error").hidden = true;
  dialog.showModal();
}

$("account").onclick = openSignIn;
$("sidebar-toggle").onclick = event => {
  const toggle = event.currentTarget;
  const sidebar = $("workspace-sidebar");
  sidebar.hidden = !sidebar.hidden;
  document.body.classList.toggle("sidebar-closed", sidebar.hidden);
  const label = sidebar.hidden ? "Open sidebar" : "Close sidebar";
  toggle.setAttribute("aria-expanded", String(!sidebar.hidden));
  toggle.setAttribute("aria-label", label);
  toggle.title = label;
};
$("cancel").onclick = () => dialog.close();
dialog.addEventListener("cancel", event => {
  if (busy) event.preventDefault();
});

async function sessionAction(action) {
  if (busy) return;
  busy = true;
  const controls = dialog.querySelectorAll("button, input");
  for (const control of controls) control.disabled = true;
  $("login-error").hidden = true;
  try {
    await action();
    dialog.close();
    notice();
    await load();
  } catch (error) {
    $("login-error").textContent = error.message;
    $("login-error").hidden = false;
  } finally {
    $("logout").hidden = !user;
    for (const control of controls) control.disabled = false;
    busy = false;
  }
}

login.onsubmit = event => {
  event.preventDefault();
  const fields = new FormData(login);
  const credentials = { username: fields.get("username").trim(), password: fields.get("password") };
  sessionAction(async () => {
    setUser(await api("auth/login", credentials));
  });
};
$("logout").onclick = () => sessionAction(async () => {
  await api("auth/logout", null);
  setUser(null);
});
window.addEventListener("hashchange", () => {
  notice();
  load();
  $("main").focus();
});

async function initialize() {
  if (location.protocol === "file:") {
    await load();
    notice("This page was opened as a local file. Open SemakDulu through the FastAPI web server to sign in.");
    return;
  }
  try {
    setUser(await api("auth/me"));
  } catch (error) {
    if (error.status !== 401) {
      notice("Could not connect to the SemakDulu API. Check that the FastAPI backend is running and that this page is served from its URL.");
    }
  }
  await load();
}

initialize();
