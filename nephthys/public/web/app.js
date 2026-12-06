"use strict";

// ---------------------------------------------------------------- helpers
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
const csrf = () => ($('meta[name="csrf"]') || {}).content || "";

function toast(message, bad = false) {
  const box = $("#toasts");
  if (!box) return;
  const el = document.createElement("div");
  el.className = "toast" + (bad ? " bad" : "");
  el.textContent = message;
  box.append(el);
  setTimeout(() => {
    // Leave the way it came in, then go
    el.classList.add("leaving");
    setTimeout(() => el.remove(), 250);
  }, bad ? 7000 : 3200);
}

async function post(url, data) {
  let response;
  try {
    response = await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-CSRF-Token": csrf(),
      },
      body: JSON.stringify(data || {}),
    });
  } catch (e) {
    return { ok: false, error: "Could not reach the server. Check your connection." };
  }
  try {
    return await response.json();
  } catch (e) {
    return { ok: false, error: `The server answered with an error (${response.status}).` };
  }
}

async function getJSON(url) {
  try {
    const response = await fetch(url, { headers: { Accept: "application/json" } });
    return await response.json();
  } catch (e) {
    return { ok: false, error: "Could not reach the server." };
  }
}

function confirmDialog(title, text, okLabel = "Delete") {
  const dialog = $("#confirm-dialog");
  if (!dialog || !dialog.showModal) return Promise.resolve(window.confirm(`${title}\n\n${text}`));
  $("#confirm-title").textContent = title;
  $("#confirm-text").textContent = text;
  $("#confirm-ok").textContent = okLabel;
  dialog.returnValue = "cancel";
  dialog.showModal();
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "ok"), { once: true });
  });
}

async function withBusy(button, work) {
  if (button.disabled) return;
  button.disabled = true;
  button.setAttribute("aria-busy", "true");
  try {
    return await work();
  } finally {
    button.disabled = false;
    button.removeAttribute("aria-busy");
  }
}

const jsonFrom = (id, fallback) => {
  const el = document.getElementById(id);
  if (!el) return fallback;
  try {
    return JSON.parse(el.textContent);
  } catch (e) {
    return fallback;
  }
};

// ---------------------------------------------------------------- theme, menu
(function () {
  const toggle = $("#theme-toggle");
  if (toggle) {
    const isDark = () =>
      document.documentElement.dataset.theme
        ? document.documentElement.dataset.theme === "dark"
        : window.matchMedia("(prefers-color-scheme: dark)").matches;
    const label = () => (toggle.textContent = isDark() ? "Light mode" : "Dark mode");
    label();
    toggle.addEventListener("click", () => {
      const next = isDark() ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      try {
        localStorage.setItem("theme", next);
      } catch (e) {}
      label();
    });
  }
  const menu = $("#menu-button");
  const sidebar = $("#sidebar");
  if (menu && sidebar) {
    menu.addEventListener("click", () => sidebar.classList.toggle("open"));
    document.addEventListener("click", (e) => {
      if (!sidebar.contains(e.target) && e.target !== menu) sidebar.classList.remove("open");
    });
  }
})();

// ---------------------------------------------------------------- Slack preview
const escapeHTML = (text) =>
  text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

const GLOBALS = jsonFrom("globals", {});

// A reasonable subset of Slack's mrkdwn, enough to judge how a message reads.
function renderSlack(source, placeholders) {
  const known = new Set(placeholders || []);
  let text = escapeHTML(source);
  const stash = [];
  const keep = (html) => {
    stash.push(html);
    return `\u0000${stash.length - 1}\u0000`;
  };

  text = text.replace(/```([\s\S]*?)```/g, (_, code) => keep(`<pre>${code}</pre>`));
  text = text.replace(/`([^`\n]+)`/g, (_, code) => keep(`<code>${code}</code>`));

  // Placeholders: ones backed by settings show their value, the rest a sample
  text = text.replace(/\{([a-z_][a-z0-9_]*)\}/g, (whole, name) => {
    if (Object.prototype.hasOwnProperty.call(GLOBALS, name)) {
      return GLOBALS[name] === "" ? keep(`<span class="unknown" title="Not set yet">${whole}</span>`) : escapeHTML(String(GLOBALS[name]));
    }
    if (known.has(name) || name === "user") return keep(`<span class="ph">${whole}</span>`);
    return keep(`<span class="unknown" title="Unknown placeholder">${whole}</span>`);
  });
  text = text.replace(/\(user\)/g, () => keep('<span class="ph">{user}</span>'));

  // Links and mentions: <url|label>, <url>, <@U…>, <#C…>, <!here>
  text = text.replace(/&lt;(https?:[^|&\s]+?)\|([^&]*?)&gt;/g, (_, url, label) =>
    keep(`<a href="${url}" target="_blank" rel="noopener noreferrer">`) + label + keep("</a>")
  );
  text = text.replace(/&lt;(https?:[^|&\s]+?)&gt;/g, (_, url) =>
    keep(`<a href="${url}" target="_blank" rel="noopener noreferrer">${url}</a>`)
  );
  text = text.replace(/&lt;@([A-Z0-9\u0000]+)(?:\|[^&]*)?&gt;/g, (_, id) => keep(`<span class="mention">@${id}</span>`));
  text = text.replace(/&lt;#([A-Z0-9\u0000]+)(?:\|([^&]*))?&gt;/g, (_, id, name) =>
    keep(`<span class="mention">#${name || id}</span>`)
  );
  text = text.replace(/&lt;!(here|channel|everyone)&gt;/g, (_, who) => keep(`<span class="mention">@${who}</span>`));

  text = text.replace(/(^|[\s(])\*([^*\n]+)\*(?=$|[\s.,!?:;)])/gm, "$1<strong>$2</strong>");
  text = text.replace(/(^|[\s(])_([^_\n]+)_(?=$|[\s.,!?:;)])/gm, "$1<em>$2</em>");
  text = text.replace(/(^|[\s(])~([^~\n]+)~(?=$|[\s.,!?:;)])/gm, "$1<s>$2</s>");
  text = text.replace(/^&gt; ?(.*)$/gm, "<blockquote>$1</blockquote>");

  let previous;
  do {
    previous = text;
    text = text.replace(/\u0000(\d+)\u0000/g, (_, i) => stash[Number(i)]);
  } while (text !== previous);
  return text;
}

function wireMessageEditor(root) {
  const input = $("[data-input]", root);
  const preview = $("[data-preview]", root);
  if (!input || !preview) return;
  const chips = $$("[data-insert]", root).map((c) => c.dataset.insert.slice(1, -1));
  const update = () => {
    preview.innerHTML = renderSlack(input.value, chips);
  };
  input.addEventListener("input", update);
  update();

  root.addEventListener("click", (e) => {
    const chip = e.target.closest("[data-insert]");
    if (chip) {
      const start = input.selectionStart ?? input.value.length;
      const end = input.selectionEnd ?? input.value.length;
      input.setRangeText(chip.dataset.insert, start, end, "end");
      input.focus();
      input.dispatchEvent(new Event("input", { bubbles: true }));
    }
    const more = e.target.closest("[data-more-chips]");
    if (more) {
      for (const name of Object.keys(GLOBALS)) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "chip";
        button.dataset.insert = `{${name}}`;
        button.textContent = `{${name}}`;
        more.before(button);
      }
      more.remove();
    }
  });
}
$$(".type-message").forEach(wireMessageEditor);

// ---------------------------------------------------------------- settings forms
(function () {
  const fields = $$(".field[data-key]");
  const bar = $("#save-bar");
  if (!fields.length || !bar) return;

  const inputOf = (field) => $("[data-input]", field);
  const valueOf = (field) => {
    const input = inputOf(field);
    if (field.dataset.type === "bool") return input.checked;
    return input.value;
  };
  const setValue = (field, value) => {
    const input = inputOf(field);
    if (field.dataset.type === "bool") input.checked = Boolean(value);
    else input.value = value == null ? "" : value;
    input.dispatchEvent(new Event("input", { bubbles: true }));
  };
  const initial = new Map(fields.map((f) => [f.dataset.key, valueOf(f)]));
  const cleared = new Set();

  const dirtyFields = () =>
    fields.filter((f) => valueOf(f) !== initial.get(f.dataset.key) || cleared.has(f.dataset.key));

  function refresh() {
    const dirty = dirtyFields();
    fields.forEach((f) => f.classList.toggle("changed", dirty.includes(f)));
    bar.hidden = dirty.length === 0;
    $("#save-count").textContent =
      dirty.length === 1 ? "1 unsaved change" : `${dirty.length} unsaved changes`;
    // Dim settings whose switch is off
    for (const field of fields) {
      const parent = field.dataset.depends;
      if (!parent) continue;
      const parentField = fields.find((f) => f.dataset.key === parent);
      if (parentField) field.classList.toggle("dim", !valueOf(parentField));
    }
  }

  function showErrors(errors) {
    for (const field of fields) {
      const slot = $("[data-error]", field);
      const message = errors[field.dataset.key];
      slot.hidden = !message;
      slot.textContent = message || "";
      inputOf(field).setAttribute("aria-invalid", message ? "true" : "false");
      if (message && field.closest("details")) field.closest("details").open = true;
    }
    const first = fields.find((f) => errors[f.dataset.key]);
    if (first) first.scrollIntoView({ block: "center", behavior: "smooth" });
  }

  async function save(button) {
    const dirty = dirtyFields();
    const values = {};
    for (const field of dirty) {
      const key = field.dataset.key;
      if (cleared.has(key)) continue;
      let value = valueOf(field);
      if (field.dataset.type === "secret" && value === "") continue;
      if (field.dataset.type === "channel") {
        const match = value.match(/\b([CG][A-Z0-9]{6,})\b/);
        if (match) value = match[1];
      }
      values[key] = value;
    }
    await withBusy(button, async () => {
      const result = await post("/admin/save", { values, clear: Array.from(cleared) });
      if (!result.ok) {
        showErrors(result.errors || {});
        toast(result.error || "Could not save.", true);
        return;
      }
      showErrors({});
      // Secrets and cleared values change what the page should show: reload for those
      if (cleared.size || dirty.some((f) => f.dataset.type === "secret")) {
        sessionStorage.setItem("toast", "Saved.");
        window.removeEventListener("beforeunload", warn);
        location.reload();
        return;
      }
      for (const field of dirty) {
        if (field.dataset.type === "channel" && values[field.dataset.key] !== undefined) {
          inputOf(field).value = values[field.dataset.key];
        }
        initial.set(field.dataset.key, valueOf(field));
        const reset = $("[data-reset]", field);
        if (reset) reset.hidden = false;
      }
      refresh();
      toast("Saved. Changes are live.");
    });
  }

  const warn = (e) => {
    if (dirtyFields().length) {
      e.preventDefault();
      e.returnValue = "";
    }
  };
  window.addEventListener("beforeunload", warn);

  document.addEventListener("input", (e) => {
    if (e.target.closest(".field[data-key]")) refresh();
  });
  document.addEventListener("change", (e) => {
    if (e.target.closest(".field[data-key]")) refresh();
  });
  $("#save").addEventListener("click", (e) => save(e.currentTarget));
  $("#discard").addEventListener("click", () => {
    cleared.clear();
    fields.forEach((f) => setValue(f, initial.get(f.dataset.key)));
    showErrors({});
    refresh();
  });
  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key === "s" && !bar.hidden) {
      e.preventDefault();
      save($("#save"));
    }
  });

  document.addEventListener("click", async (e) => {
    const reset = e.target.closest("[data-reset]");
    if (reset) {
      const field = reset.closest(".field");
      const sure = await confirmDialog(
        "Reset to default?",
        `"${field.dataset.label}" goes back to its original value straight away.`,
        "Reset"
      );
      if (!sure) return;
      const result = await post("/admin/reset", { keys: [field.dataset.key] });
      if (!result.ok) return toast(result.error || "Could not reset.", true);
      const value = result.values[field.dataset.key];
      setValue(field, field.dataset.type === "json" && value && typeof value === "object" ? "" : value);
      initial.set(field.dataset.key, valueOf(field));
      reset.hidden = true;
      refresh();
      toast("Reset to default.");
    }
    const clear = e.target.closest("[data-clear]");
    if (clear) {
      const field = clear.closest(".field");
      cleared.add(field.dataset.key);
      inputOf(field).value = "";
      inputOf(field).placeholder = "Will be removed when you save";
      clear.hidden = true;
      refresh();
    }
    const test = e.target.closest("[data-test]");
    if (test) {
      const field = test.closest(".field");
      await withBusy(test, async () => {
        const result = await post("/admin/test-message", { text: valueOf(field) });
        toast(result.ok ? "Sent. Check your DMs from the bot." : result.error, !result.ok);
      });
    }
  });

  refresh();
})();

// A toast carried across a reload
(function () {
  try {
    const message = sessionStorage.getItem("toast");
    if (message) {
      sessionStorage.removeItem("toast");
      toast(message);
    }
  } catch (e) {}
  if (location.search.includes("imported=1")) toast("Import finished.");
})();

// Jump to and highlight the setting named in the URL (from search)
(function () {
  const highlight = () => {
    if (!location.hash.startsWith("#f-")) return;
    const field = document.getElementById(decodeURIComponent(location.hash.slice(1)));
    if (!field) return;
    if (field.closest("details")) field.closest("details").open = true;
    field.scrollIntoView({ block: "center" });
    field.classList.remove("found");
    void field.offsetWidth;
    field.classList.add("found");
  };
  window.addEventListener("hashchange", highlight);
  highlight();
})();

// ---------------------------------------------------------------- pickers
(function () {
  const pickers = $$("[data-picker]");
  if (!pickers.length) return;
  const timers = new WeakMap();

  async function describe(input) {
    const label = $("[data-picker-name]", input.closest(".picker"));
    if (!label) return;
    const match = input.value.match(/\b([A-Z][A-Z0-9]{6,})\b/);
    label.classList.remove("bad");
    if (!match) {
      label.textContent = input.value.trim() ? "Not a Slack ID" : "";
      label.classList.toggle("bad", Boolean(input.value.trim()));
      return;
    }
    label.textContent = "…";
    const result = await getJSON(
      `/admin/api/lookup?type=${input.dataset.picker}&id=${encodeURIComponent(match[1])}`
    );
    label.textContent = result.ok ? result.name : result.error || "Not found";
    label.classList.toggle("bad", !result.ok);
  }

  for (const input of pickers) {
    describe(input);
    input.addEventListener("input", () => {
      clearTimeout(timers.get(input));
      timers.set(input, setTimeout(() => describe(input), 400));
    });
  }

  const loaded = new Set();
  document.addEventListener("focusin", async (e) => {
    const kind = e.target.dataset && e.target.dataset.picker;
    if (!kind || loaded.has(kind)) return;
    loaded.add(kind);
    const list = document.getElementById(`picker-${kind}`);
    const result = await getJSON(`/admin/api/suggest?type=${kind}`);
    if (!list || !result.ok) return;
    for (const item of result.items) {
      const option = document.createElement("option");
      option.value = item.id;
      option.label = item.name;
      list.append(option);
    }
  });
})();

// ---------------------------------------------------------------- settings search
(function () {
  const input = $("#settings-search");
  const results = $("#search-results");
  const index = jsonFrom("search-index", []);
  if (!input || !results) return;
  let active = -1;

  function show() {
    const query = input.value.trim().toLowerCase();
    results.replaceChildren();
    active = -1;
    if (!query) {
      results.hidden = true;
      return;
    }
    const words = query.split(/\s+/);
    const hits = index
      .filter((item) => {
        const haystack = `${item.label} ${item.where} ${item.help}`.toLowerCase();
        return words.every((w) => haystack.includes(w));
      })
      .slice(0, 12);
    if (!hits.length) {
      const none = document.createElement("div");
      none.className = "none";
      none.textContent = "No setting matches that.";
      results.append(none);
    }
    for (const hit of hits) {
      const link = document.createElement("a");
      link.href = hit.url;
      link.textContent = hit.label;
      const where = document.createElement("small");
      where.textContent = hit.where;
      link.append(where);
      results.append(link);
    }
    results.hidden = false;
  }

  input.addEventListener("input", show);
  input.addEventListener("focus", show);
  input.addEventListener("keydown", (e) => {
    const links = $$("a", results);
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!links.length) return;
      active = (active + (e.key === "ArrowDown" ? 1 : -1) + links.length) % links.length;
      links.forEach((l, i) => l.classList.toggle("active", i === active));
      links[active].scrollIntoView({ block: "nearest" });
    } else if (e.key === "Enter") {
      const target = links[active] || links[0];
      if (target) location.href = target.href;
    } else if (e.key === "Escape") {
      results.hidden = true;
      input.blur();
    }
  });
  document.addEventListener("click", (e) => {
    if (!e.target.closest(".search")) results.hidden = true;
    else if (e.target.closest(".search-results a")) results.hidden = true;
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "/" && !/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName)) {
      e.preventDefault();
      input.focus();
    }
  });
})();

// ---------------------------------------------------------------- past tickets import
(function () {
  const root = $("[data-backfill]");
  if (!root) return;
  const startButton = $("[data-backfill-start]", root);
  const stopButton = $("[data-backfill-stop]", root);
  const out = $(".backfill-progress", root);
  let timer = null;

  function show(state) {
    startButton.disabled = state.running;
    stopButton.hidden = !state.running;
    stopButton.disabled = state.stopping;
    if (!state.started_at) return;
    const parts = [
      `${state.imported} imported (${state.imported_open} still open)`,
      `${state.already} already had a ticket`,
      `${state.skipped} not questions`,
    ];
    if (state.cleaned) parts.push(`${state.cleaned} deleted questions tidied up`);
    if (state.failed) parts.push(`${state.failed} failed, see the log on the Status page`);
    let lead;
    if (state.running) {
      lead = state.stopping ? "Stopping…" : state.waiting ? "Waiting for Slack's rate limit…" : `Reading the ${state.phase}…`;
      if (state.reached) lead += ` Reached ${new Date(state.reached * 1000).toLocaleDateString()}.`;
    } else {
      lead = state.error || "Finished.";
    }
    out.replaceChildren();
    const first = document.createElement("strong");
    first.textContent = lead;
    if (!state.running && state.error) first.className = "bad-text";
    out.append(first, ` ${state.scanned} messages read: ${parts.join(", ")}.`);
    out.hidden = false;
    if (!state.running && !state.error) {
      $(".backfill-last", root).textContent = "Last finished just now.";
    }
  }

  async function poll() {
    const state = await getJSON("/admin/backfill/status");
    if (state.ok === false) return;
    show(state);
    if (!state.running) {
      clearInterval(timer);
      timer = null;
    }
  }
  const watch = () => {
    if (!timer) timer = setInterval(poll, 2000);
  };

  startButton.addEventListener("click", () =>
    withBusy(startButton, async () => {
      const days = $("[data-backfill-days]", root).value.trim();
      const result = await post("/admin/backfill", { days: days ? Number(days) : null });
      if (!result.ok) return toast(result.error || "Could not start the import.", true);
      show(result);
      watch();
    })
  );
  stopButton.addEventListener("click", async () => {
    const result = await post("/admin/backfill", { action: "stop" });
    if (result.ok) show(result);
  });

  let initial = {};
  try {
    initial = JSON.parse(root.dataset.backfill);
  } catch (e) {}
  show(initial);
  if (initial.running) watch();
})();

// ---------------------------------------------------------------- simple buttons
document.addEventListener("click", async (e) => {
  const poster = e.target.closest("[data-post]");
  if (poster) {
    await withBusy(poster, async () => {
      let body = {};
      try {
        body = poster.dataset.body ? JSON.parse(poster.dataset.body) : {};
      } catch (err) {}
      const result = await post(poster.dataset.post, body);
      if (!result.ok) return toast(result.error || "That did not work.", true);
      if (poster.dataset.reload !== undefined) {
        sessionStorage.setItem("toast", poster.dataset.done || "Done.");
        location.reload();
      } else {
        toast(poster.dataset.done || "Done.");
      }
    });
  }

  const faqCheck = e.target.closest("[data-faq-check]");
  if (faqCheck) {
    await withBusy(faqCheck, async () => {
      const result = await post("/admin/faq/check", {});
      const list = $("#faq-sample");
      list.replaceChildren();
      list.hidden = true;
      if (!result.ok) return toast(result.error || "Could not read the FAQ.", true);
      toast(`Found ${result.count} question${result.count === 1 ? "" : "s"}.`);
      for (const question of result.sample) {
        const item = document.createElement("li");
        item.textContent = question;
        list.append(item);
      }
      list.hidden = result.sample.length === 0;
    });
  }

  const mcpToken = e.target.closest("[data-mcp-token]");
  if (mcpToken) {
    const action = mcpToken.dataset.mcpToken;
    if (action === "revoke") {
      const sure = await confirmDialog("Revoke the token?", "Anything using it stops working straight away.", "Revoke");
      if (!sure) return;
    }
    await withBusy(mcpToken, async () => {
      const result = await post("/admin/mcp/token", { action });
      if (!result.ok) return toast(result.error || "That did not work.", true);
      if (action === "revoke") {
        sessionStorage.setItem("toast", "Token revoked.");
        return location.reload();
      }
      $("#mcp-command").textContent = result.command;
      $("#mcp-result").hidden = false;
      toast("Token created. Copy the command below.");
    });
  }

  const saver = e.target.closest("[data-save]");
  if (saver) {
    await withBusy(saver, async () => {
      const result = await post("/admin/save", { values: JSON.parse(saver.dataset.save) });
      if (!result.ok) return toast(result.error || "Could not save.", true);
      sessionStorage.setItem("toast", saver.dataset.done || "Saved.");
      location.reload();
    });
  }

  const merger = e.target.closest("[data-merge-run]");
  if (merger) {
    const root = merger.closest(".manifest-merge");
    const save = $("[data-merge-save]", root);
    await withBusy(merger, async () => {
      const result = await post(root.dataset.mergeUrl, {
        manifest: $("textarea", root).value,
        save: Boolean(save && save.checked),
      });
      if (!result.ok) return toast(result.error || "That did not work.", true);
      // One span per line, so the text of the block stays plain JSON for Copy
      const pre = $("pre", root);
      pre.replaceChildren();
      result.lines.forEach((line, i) => {
        const span = document.createElement("span");
        span.className = "line" + (line.mark ? " " + line.mark : "");
        span.textContent = line.text;
        if (line.old !== undefined) span.title = `Was: ${line.old}`;
        pre.append(span, i < result.lines.length - 1 ? "\n" : "");
      });
      const list = $(".merge-summary", root);
      list.replaceChildren();
      for (const change of result.summary) {
        const item = document.createElement("li");
        item.textContent = change;
        list.append(item);
      }
      const count = result.summary.length;
      let status = count
        ? `${count} change${count === 1 ? "" : "s"}. Everything else is as you pasted it.`
        : "Nothing to change: your manifest already has everything the bot needs.";
      if (result.saved) status += " Your own additions were saved to Extra manifest.";
      $(".merge-status", root).textContent = status;
      $(".merge-result", root).hidden = false;
      if (result.saved && result.current && $("#manifest")) $("#manifest").textContent = result.current;
    });
  }

  const copy = e.target.closest("[data-copy]");
  if (copy) {
    const source = $(copy.dataset.copy);
    try {
      await navigator.clipboard.writeText(source.textContent);
      copy.textContent = "Copied";
      setTimeout(() => (copy.textContent = "Copy"), 1500);
    } catch (err) {
      const range = document.createRange();
      range.selectNodeContents(source);
      const selection = getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      toast("Press Ctrl+C or ⌘C to copy.");
    }
  }

  const close = e.target.closest("[data-close]");
  if (close) close.closest("dialog").close();

  const rollback = e.target.closest("[data-rollback]");
  if (rollback) {
    const sure = await confirmDialog(
      "Roll back this change?",
      "The setting goes back to its Before value straight away.",
      "Roll back"
    );
    if (!sure) return;
    const result = await post("/admin/history/rollback", { id: Number(rollback.dataset.rollback) });
    if (!result.ok) return toast(result.error, true);
    sessionStorage.setItem("toast", "Rolled back.");
    location.reload();
  }

  const role = e.target.closest("[data-role]");
  if (role) {
    const makeAdmin = role.dataset.role === "1";
    if (!makeAdmin) {
      const sure = await confirmDialog(
        "Remove admin?",
        "They keep helper access if they are in the team channel.",
        "Remove admin"
      );
      if (!sure) return;
    }
    const result = await post("/admin/users/role", { slack_id: role.dataset.slackId, admin: makeAdmin });
    if (!result.ok) return toast(result.error, true);
    sessionStorage.setItem("toast", makeAdmin ? "Made admin." : "Admin removed.");
    location.reload();
  }

  const deleteKey = e.target.closest("[data-delete-key]");
  if (deleteKey) {
    const sure = await confirmDialog(
      "Delete this API key?",
      `"${deleteKey.dataset.keyLabel}" stops working straight away.`
    );
    if (!sure) return;
    const response = await fetch(`/lobby/api_keys/${deleteKey.dataset.deleteKey}`, { method: "DELETE" });
    if (response.ok) location.reload();
    else toast("Could not delete the key.", true);
  }
});

(function () {
  const form = $("#promote-form");
  if (!form) return;
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const result = await post("/admin/users/role", { slack_id: form.slack_id.value.trim(), admin: true });
    if (!result.ok) return toast(result.error, true);
    sessionStorage.setItem("toast", "Made admin.");
    location.reload();
  });
})();

// Checkboxes that reveal another control (export passphrase)
for (const box of $$("[data-reveals]")) {
  const target = $(box.dataset.reveals);
  const sync = () => {
    target.hidden = !box.checked;
    const input = $("input", target);
    if (input) input.required = box.checked;
  };
  box.addEventListener("change", sync);
  sync();
}

for (const el of $$("[data-epoch-full]")) {
  const when = new Date(Number(el.dataset.epochFull) * 1000);
  el.textContent = `${el.textContent} at ${when.toLocaleTimeString()}`;
}

// Log times in the reader's timezone
for (const el of $$("[data-epoch]")) {
  const when = new Date(Number(el.dataset.epoch) * 1000);
  el.textContent = `${when.toLocaleTimeString()} ${el.textContent}`;
}

// ---------------------------------------------------------------- sortable lists
// Reorder rows by dragging their handle. The row follows the pointer exactly,
// from where it was grabbed, and the others move out of its way; on release it
// settles into its slot. The handle also takes the arrow keys. `onChange` runs
// after the order has changed.
function makeSortable(list, onChange) {
  const rows = () => $$(".item[data-id]", list);

  // Change the order while keeping every other row visually where it is, then
  // let the displaced rows glide to their new places.
  function reflow(item, place) {
    const others = rows().filter((row) => row !== item);
    const before = new Map(others.map((row) => [row, row.getBoundingClientRect().top]));
    place();
    for (const row of others) {
      const shift = before.get(row) - row.getBoundingClientRect().top;
      if (!shift) continue;
      row.style.transition = "none";
      row.style.transform = `translateY(${shift}px)`;
      requestAnimationFrame(() => {
        row.style.transition = "transform 200ms cubic-bezier(0.23, 1, 0.32, 1)";
        row.style.transform = "";
      });
    }
  }

  list.addEventListener("pointerdown", (e) => {
    const grip = e.target.closest(".grip");
    if (!grip || e.button > 0) return;
    const item = grip.closest(".item[data-id]");
    e.preventDefault();
    grip.setPointerCapture(e.pointerId);
    let startY = e.clientY;
    let slotTop = item.getBoundingClientRect().top;
    item.classList.remove("settling");
    item.classList.add("lifted");

    const move = (ev) => {
      item.style.transform = `translateY(${ev.clientY - startY}px)`;
      const box = item.getBoundingClientRect();
      const middle = box.top + box.height / 2;
      const previous = item.previousElementSibling;
      const next = item.nextElementSibling;
      // Swaps move the neighbour, never the dragged row: re-inserting the row
      // being dragged would make the browser drop its pointer capture.
      let swapped = false;
      if (previous && previous.matches(".item[data-id]") && middle < previous.getBoundingClientRect().top + previous.offsetHeight / 2) {
        reflow(item, () => item.after(previous));
        swapped = true;
      } else if (next && next.matches(".item[data-id]") && middle > next.getBoundingClientRect().top + next.offsetHeight / 2) {
        reflow(item, () => item.before(next));
        swapped = true;
      }
      if (swapped) {
        // The row's slot moved under it: re-base so it stays under the pointer
        item.style.transform = "";
        const newTop = item.getBoundingClientRect().top;
        startY += newTop - slotTop;
        slotTop = newTop;
        item.style.transform = `translateY(${ev.clientY - startY}px)`;
      }
    };
    const drop = () => {
      grip.removeEventListener("pointermove", move);
      grip.removeEventListener("pointerup", drop);
      grip.removeEventListener("pointercancel", drop);
      item.classList.add("settling");
      item.classList.remove("lifted");
      item.style.transform = "";
      item.addEventListener("transitionend", () => item.classList.remove("settling"), { once: true });
      onChange();
    };
    grip.addEventListener("pointermove", move);
    grip.addEventListener("pointerup", drop);
    grip.addEventListener("pointercancel", drop);
  });

  let keyTimer = null;
  list.addEventListener("keydown", (e) => {
    const grip = e.target.closest(".grip");
    if (!grip || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
    e.preventDefault();
    const item = grip.closest(".item[data-id]");
    const target = e.key === "ArrowUp" ? item.previousElementSibling : item.nextElementSibling;
    if (!target || !target.matches(".item[data-id]")) return;
    reflow(item, () => (e.key === "ArrowUp" ? target.before(item) : target.after(item)));
    grip.focus();
    clearTimeout(keyTimer);
    keyTimer = setTimeout(onChange, 600);
  });
}

// App Home tabs: the order is a setting, saved with the rest of the page
(function () {
  const list = $("#tab-list");
  if (!list) return;
  const field = document.getElementById(`f-${list.dataset.orderKey}`);
  const input = $("[data-input]", field);
  const current = () => $$(".item[data-id]", list).map((row) => row.dataset.id).join(" ");
  makeSortable(list, () => {
    if (input.value === current()) return;
    input.value = current();
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  // Discard puts the old order back in the field: make the rows follow it
  input.addEventListener("input", () => {
    if (input.value === current()) return;
    for (const id of input.value.split(" ")) {
      const row = $(`.item[data-id="${id}"]`, list);
      if (row) list.append(row);
    }
  });
})();

// ---------------------------------------------------------------- dialogs with forms
function showFormErrors(form, errors) {
  for (const slot of $$("[data-error-for]", form)) {
    const message = (errors || {})[slot.dataset.errorFor];
    slot.hidden = !message;
    slot.textContent = message || "";
  }
}

// Macros
(function () {
  const dialog = $("#macro-dialog");
  const form = $("#macro-form");
  const list = $("#macro-list");
  if (!dialog || !form) return;
  let editing = null;

  function open(macro) {
    editing = macro ? macro.id : null;
    $("#macro-dialog-title").textContent = macro ? `Edit ?${macro.name}` : "Add a macro";
    form.name.value = macro ? macro.name : "";
    form.aliases.value = macro ? macro.aliases : "";
    form.message.value = macro ? macro.message : "";
    form.resolve_ticket.checked = macro ? macro.resolve_ticket : true;
    form.can_run_on_closed.checked = macro ? macro.can_run_on_closed : false;
    form.post_as_helper.checked = macro ? macro.post_as_helper : false;
    form.enabled.checked = macro ? macro.enabled : true;
    $("[data-macro-delete]", form).hidden = !macro;
    showFormErrors(form, {});
    form.message.dispatchEvent(new Event("input", { bubbles: true }));
    dialog.showModal();
    (macro ? form.message : form.name).focus();
  }

  document.addEventListener("click", async (e) => {
    if (e.target.closest("[data-macro-new]")) open(null);
    const edit = e.target.closest("[data-macro-edit]");
    if (edit) open(JSON.parse(edit.closest("[data-macro]").dataset.macro));
    if (e.target.closest("[data-macro-delete]") && editing !== null) {
      dialog.close();
      const sure = await confirmDialog("Delete this macro?", `?${form.name.value} stops working straight away.`);
      if (!sure) return dialog.showModal();
      const result = await post("/admin/macros/delete", { id: editing });
      if (!result.ok) return toast(result.error, true);
      sessionStorage.setItem("toast", "Macro deleted.");
      location.reload();
    }
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const result = await post("/admin/macros/save", {
      id: editing,
      name: form.name.value,
      aliases: form.aliases.value,
      message: form.message.value,
      resolve_ticket: form.resolve_ticket.checked,
      can_run_on_closed: form.can_run_on_closed.checked,
      post_as_helper: form.post_as_helper.checked,
      enabled: form.enabled.checked,
    });
    if (!result.ok) {
      showFormErrors(form, result.errors);
      if (!result.errors) toast(result.error, true);
      return;
    }
    sessionStorage.setItem("toast", "Macro saved.");
    location.reload();
  });

  if (list) {
    let saved = $$(".item[data-id]", list).map((row) => row.dataset.id).join();
    makeSortable(list, async () => {
      const order = $$(".item[data-id]", list).map((item) => Number(item.dataset.id));
      if (order.join() === saved) return;
      const result = await post("/admin/macros/reorder", { order });
      if (result.ok) saved = order.join();
      toast(result.ok ? "Order saved." : result.error, !result.ok);
    });
  }
})();

// Tags
(function () {
  const dialog = $("#tag-dialog");
  const form = $("#tag-form");
  if (!dialog || !form) return;
  let editing = null;
  let kind = "team";

  function open(tag, newKind) {
    kind = tag ? tag.kind : newKind;
    editing = tag ? tag.id : null;
    $("#tag-dialog-title").textContent =
      (tag ? "Edit " : "Add a ") + (kind === "team" ? "team tag" : "category");
    form.name.value = tag ? tag.name : "";
    form.slug.value = tag && tag.slug ? tag.slug : "";
    form.description.value = tag && tag.description ? tag.description : "";
    for (const el of $$("[data-category-only]", form)) el.hidden = kind !== "category";
    form.slug.required = kind === "category";
    $("[data-tag-delete]", form).hidden = !tag;
    showFormErrors(form, {});
    dialog.showModal();
    form.name.focus();
  }

  form.name.addEventListener("input", () => {
    if (kind === "category" && editing === null) {
      form.slug.value = form.name.value.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "");
    }
  });

  document.addEventListener("click", async (e) => {
    const add = e.target.closest("[data-tag-new]");
    if (add) open(null, add.dataset.tagNew);
    const edit = e.target.closest("[data-tag-edit]");
    if (edit) open(JSON.parse(edit.closest("[data-tag]").dataset.tag));
    if (e.target.closest("[data-tag-delete]") && editing !== null) {
      dialog.close();
      const sure = await confirmDialog(
        "Delete this tag?",
        kind === "team"
          ? "It is removed from every ticket and its subscribers stop getting DMs."
          : "Tickets with this category lose it."
      );
      if (!sure) return dialog.showModal();
      const result = await post("/admin/tags/delete", { kind, id: editing });
      if (!result.ok) return toast(result.error, true);
      sessionStorage.setItem("toast", "Tag deleted.");
      location.reload();
    }
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const result = await post("/admin/tags/save", {
      kind,
      id: editing,
      name: form.name.value,
      slug: form.slug.value,
      description: form.description.value,
    });
    if (!result.ok) {
      showFormErrors(form, result.errors);
      if (!result.errors) toast(result.error, true);
      return;
    }
    sessionStorage.setItem("toast", "Tag saved.");
    location.reload();
  });
})();
