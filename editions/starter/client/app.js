// Minimal zero-build, CSP-strict smoke client (no innerHTML, no inline scripts).

import { aiControls } from "./settings.js";

const root = document.getElementById("app");
const CSRF_HEADER = { "X-Requested-With": "governed-app" };

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
    else if (v === true) node.setAttribute(k, "");
    else node.setAttribute(k, String(v));
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return node;
}

async function api(method, path, body = undefined) {
  const headers = method === "GET" ? {} : { ...CSRF_HEADER, "Content-Type": "application/json" };
  const res = await fetch(path, {
    method,
    headers,
    credentials: "same-origin",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (res.status === 204) return null;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const error = new Error(data?.error?.message || `HTTP ${res.status}`);
    error.code = data?.error?.code;
    throw error;
  }
  return data;
}

async function boot() {
  try {
    const me = await api("GET", "/api/v1/me");
    await renderWorkspace(me);
  } catch {
    renderAuth();
  }
}

function renderAuth(statusMsg = "", lastGroupId = "") {
  const gName = el("input", { placeholder: "Workspace name", required: true });
  const uName = el("input", { placeholder: "Owner username", required: true });
  const dName = el("input", { placeholder: "Display name", required: true });
  const pass = el("input", { type: "password", placeholder: "Passphrase (min 8 chars)", required: true });
  const status = el("p", { class: "muted" }, statusMsg);

  const createForm = el("form", {
    class: "card",
    onsubmit: async (e) => {
      e.preventDefault();
      try {
        await api("POST", "/api/v1/groups", {
          group_name: gName.value,
          owner_username: uName.value,
          owner_display_name: dName.value,
          passphrase: pass.value,
        });
        await boot();
      } catch (err) {
        status.textContent = err.message;
      }
    },
  },
    el("h1", {}, "Governed AI Starter"),
    el("p", { class: "muted" }, "Create an encrypted multi-tenant workspace to explore RLS, consent gates, and server-proxied Style B AI drafts."),
    gName, uName, dName, pass,
    el("div", { class: "row" }, el("button", { type: "submit", class: "primary" }, "Create workspace")));

  const loginGid = el("input", { placeholder: "Workspace UUID", value: lastGroupId, required: true });
  const loginUser = el("input", { placeholder: "Username", required: true });
  const loginPass = el("input", { type: "password", placeholder: "Passphrase", required: true });

  const loginForm = el("form", {
    class: "card",
    onsubmit: async (e) => {
      e.preventDefault();
      try {
        await api("POST", "/api/v1/session", {
          group_id: loginGid.value,
          username: loginUser.value,
          passphrase: loginPass.value,
        });
        await boot();
      } catch (err) {
        status.textContent = err.message;
      }
    },
  },
    el("h2", {}, "Sign in to existing workspace"),
    loginGid, loginUser, loginPass,
    el("div", { class: "row" }, el("button", { type: "submit" }, "Sign in")));

  root.replaceChildren(createForm, loginForm, status);
}

function exportPanel(me) {
  const activity = me.role === "owner" ? "Workspace activity" : "My activity";
  const scope = el("select", { "aria-label": "Export scope" },
    el("option", { value: "activity" }, activity + " only"),
    el("option", { value: "workspace" }, "Full export with visible notes"));
  const pass = el("input", { type: "password", required: true, autocomplete: "current-password",
    placeholder: "Confirm passphrase", "aria-label": "Confirm export passphrase" });
  const submit = el("button", { type: "submit" }, "Download ZIP");
  const status = el("p", { class: "muted", role: "status" });
  const form = el("form", { class: "panel", onsubmit: async (event) => {
    event.preventDefault();
    const selected = scope.value;
    submit.disabled = scope.disabled = pass.disabled = true;
    status.textContent = "Preparing export…";
    try {
      const token = await api("POST", "/api/v1/group/export?scope=" + selected, { passphrase: pass.value });
      pass.value = "";
      if (token.scope !== selected) throw new Error("Export scope unavailable. Reload the page.");
      const response = await fetch(token.download_url, { credentials: "same-origin", cache: "no-store" });
      if (!response.ok || response.headers.get("X-Export-Scope") !== selected) {
        throw new Error("Could not confirm the requested export. Please try again.");
      }
      const href = URL.createObjectURL(await response.blob());
      el("a", { href, download: selected + "-export.zip" }).click();
      setTimeout(() => URL.revokeObjectURL(href), 60000);
      status.textContent = "ZIP prepared. Keep the downloaded file private.";
    } catch (err) {
      status.textContent = err.message;
    } finally {
      pass.value = "";
      submit.disabled = scope.disabled = pass.disabled = false;
    }
  } },
    el("p", { class: "muted" }, "Activity includes IDs and AI decisions. A full export also contains decrypted notes and member details."),
    el("div", { class: "row" }, scope, pass, submit), status);
  return el("details", {}, el("summary", {}, "Export data"), form);
}

async function renderWorkspace(me) {
  const { notes, max_note_chars: limit } = await api("GET", "/api/v1/notes");
  const controls = aiControls(me, { root, el, button, api });
  const title = el("input", { placeholder: "Note title", required: true });
  const body = el("textarea", { placeholder: "Encrypted note body..." });
  const vis = el("select", {},
    el("option", { value: "private" }, "Private (personal)"),
    el("option", { value: "shared" }, "Shared (requires recorded participants’ consent)"),
    el("option", { value: "restricted" }, "Restricted (floor-locked to regional/local AI)"));
  const notice = el("p", { class: "muted" });
  const create = el("button", { type: "submit", class: "primary" }, "Save note");
  const count = noteCounter(body, create, limit);

  const header = el("section", { class: "card" },
    el("div", { class: "row" },
      el("strong", {}, `${me.group_name} · ${me.display_name} (${me.role})`),
      el("span", { class: "badge" }, `Workspace ID: ${me.group_id}`),
      el("button", {
        type: "button",
        onclick: async () => {
          await api("DELETE", "/api/v1/session");
          renderAuth("Signed out.", me.group_id);
        },
      }, "Sign out")), controls.panel);

  if (me.permissions.includes("export_data")) header.append(exportPanel(me));

  const form = el("form", {
    class: "card",
    onsubmit: async (e) => {
      e.preventDefault();
      try {
        const saved = await api("POST", "/api/v1/notes", {
          title: title.value, body: body.value, visibility: vis.value,
        });
        form.after(noteCard(saved, limit, controls));
        form.reset();
        body.dispatchEvent(new Event("input"));
        notice.textContent = "";
      } catch (err) {
        notice.textContent = err.message;
      }
    },
  },
    el("h2", {}, "New encrypted note"),
    title, body, count,
    el("div", { class: "row" }, vis, create),
    notice);

  root.replaceChildren(header);
  if (me.permissions.includes("manage_notes")) root.append(form);
  root.append(...notes.map((note) => noteCard(note, limit, controls)));
}

// Count Unicode code points like the API. HTML maxlength counts UTF-16 units.
function noteCounter(area, save, limit) {
  const count = el("p", { class: "muted", role: "status" });
  function update() {
    const left = limit - Array.from(area.value).length;
    save.disabled = left < 0;
    count.textContent = left < 0
      ? "Shorten the note by " + (-left) + " characters to save."
      : left + " characters remaining";
  }
  area.addEventListener("input", update);
  update();
  return count;
}

function button(label, onclick, primary = false) {
  return el("button", { type: "button", class: primary ? "primary" : null, onclick }, label);
}

function noteCard(note, limit, controls) {
  const url = "/api/v1/notes/" + note.id;
  const panel = el("section", { class: "panel" });
  const status = el("p", { role: "status", class: "muted" });
  const saved = el("div", { class: "panel" });
  const card = el("article", { class: "card" }, saved, panel, status);

  function showSaved(current) {
    saved.replaceChildren(
      el("div", { class: "row" }, el("strong", {}, current.title),
        el("span", { class: "badge" }, current.visibility + " · revision " + current.revision)),
      el("p", { class: "note-body" }, current.body || "(empty)"));
  }
  showSaved(note);

  function replace(current) {
    card.replaceWith(noteCard(current, limit, controls));
  }

  async function reload() {
    try {
      replace(await api("GET", url));
    } catch (err) {
      if (err.code === "not_found") card.remove();
      else status.textContent = err.message;
    }
  }

  function review(draft = "", backend = "", requestId = undefined) {
    status.textContent = "";
    const proposed = el("textarea", { rows: 7, "aria-label": "Proposed note" });
    const combined = (body) => [body, draft].filter(Boolean).join("\n\n");
    proposed.value = combined(note.body);
    const conflict = el("div", { class: "panel" });
    const history = el("div", { class: "panel" });
    let base = note;
    const save = button(draft ? "Approve and save" : "Save changes", async () => {
      save.disabled = true;
      proposed.readOnly = true;
      status.textContent = "Saving…";
      try {
        replace(await api("PATCH", url, {
          body: proposed.value, revision: base.revision, draft_request_id: requestId,
        }));
      } catch (err) {
        status.textContent = err.message;
        if (err.code !== "note_conflict") {
          save.disabled = false;
          proposed.readOnly = false;
          return;
        }
        // Never retry with a newer revision behind the user's back.
        async function showLatest() {
          try {
            const latest = await api("GET", url);
            showSaved(latest);
            conflict.replaceChildren(
              el("strong", {}, "The latest saved note is shown above. Your unsaved text is below."),
              button(draft ? "Review latest with draft" : "Edit latest version", () => {
                history.prepend(el("details", { open: true },
                  el("summary", {}, "Your previous unsaved text"),
                  el("p", { class: "note-body" }, proposed.value)));
                base = latest;
                proposed.value = combined(latest.body);
                proposed.readOnly = false;
                proposed.dispatchEvent(new Event("input"));
                conflict.replaceChildren();
                status.textContent = "Review your changes against the latest note before saving.";
                proposed.focus();
              }));
          } catch (loadError) {
            status.textContent = loadError.message;
            conflict.replaceChildren(button("Retry loading latest", showLatest));
          }
        }
        await showLatest();
      }
    }, true);
    const count = noteCounter(proposed, save, limit);
    const actions = el("div", { class: "row" }, save);
    if (draft) {
      const original = el("textarea", { readonly: true, rows: 4, "aria-label": "Original draft" });
      original.value = draft;
      panel.replaceChildren(el("strong", {}, "Draft via " + backend), original);
      actions.append(button("Copy draft", async () => {
        try {
          await navigator.clipboard.writeText(draft);
          status.textContent = "Draft copied.";
        } catch {
          original.focus();
          original.select();
          status.textContent = "Draft selected. Use your device’s copy command.";
        }
      }));
    } else {
      panel.replaceChildren();
    }
    actions.append(button("Discard", reload));
    panel.append(conflict, history, el("strong", {}, "Proposed note"), proposed, count, actions);
  }

  const edit = button("Edit note", () => review());
  const suggest = button("Suggest action items", async () => {
    edit.disabled = true;
    suggest.disabled = true;
    status.textContent = "";
    const initialVersion = controls.version;
    try {
      const actions = url + "/assistant/actions/";
      const initial = await api("POST", actions + "preview");
      if (initial.revision !== note.revision) {
        status.textContent = "The note changed. Reload it before previewing.";
        panel.replaceChildren(button("Reload note", reload));
        return;
      }
      function showPreview(preview, version) {
        if (version === controls.version && controls.workspace === false) controls.syncWorkspace(true);
        const area = el("textarea", { "aria-label": "Prompt preview", rows: 6 });
        area.value = preview.preview_text;
        const count = el("p", { class: "muted", role: "status" });
        const destination = el("select", { "aria-label": "AI destination" },
          preview.destinations.map((route) => el("option", { value: route.id }, route.id)));
        destination.value = preview.preferred_backend_id;
        const description = el("p", { class: "muted" });
        // An in-flight preview may return after a settings change.
        let ref = version === controls.version && controls.consent && controls.workspace ? preview.preview_ref : null;
        const cancel = button("Cancel and reload", reload);
        const submit = button("", async () => {
          submit.disabled = true;
          cancel.disabled = true;
          destination.disabled = true;
          area.readOnly = true;
          const body = {
            prompt_text: area.value, revision: preview.revision, preferred_backend_id: destination.value,
          };
          const requestedVersion = controls.version;
          try {
            if (!ref || body.prompt_text !== preview.preview_text ||
                body.preferred_backend_id !== preview.preferred_backend_id) {
              status.textContent = "Checking your changes…";
              const updated = await api("POST", actions + "preview", body);
              showPreview(updated, requestedVersion);
              status.textContent = "Review the updated text and destination. Nothing has been sent to the model.";
              return;
            }
            status.textContent = "Generating draft…";
            const result = await api("POST", actions + "execute", {
              ...body, preview_ref: ref, approve_send: true,
            });
            const items = result.draft.action_items.map((item) => "- " + item).join("\n");
            review("Action items:\n" + items, result.backend_id, result.request_id);
          } catch (err) {
            ref = null;
            cancel.disabled = false;
            if (err.code === "assistant_off" && requestedVersion === controls.version && controls.workspace === true) {
              controls.syncWorkspace(false);
            }
            status.textContent = err.message;
            if (err.code !== "note_conflict") {
              destination.disabled = false;
              area.readOnly = false;
              updatePrompt();
            }
          }
        }, true);
        function updatePrompt() {
          const route = preview.destinations[destination.selectedIndex];
          description.textContent = route.label + " · " + route.quality;
          const chars = Array.from(area.value).length;
          const bytes = new TextEncoder().encode(JSON.stringify(area.value)).length - 2;
          const warning = !controls.consent || !controls.workspace
            ? "Confirm that your consent and workspace AI are both on before reviewing."
            : area.value === preview.preview_text && preview.prompt_warning;
          const over = chars > preview.max_prompt_chars || bytes > preview.max_prompt_bytes;
          submit.disabled = over || !area.value.trim() || Boolean(warning);
          submit.textContent = ref ? "Approve and send" : "Review changes";
          count.textContent = warning || ((over ? "Shorten the prompt. " : "") +
            chars + " / " + preview.max_prompt_chars + " characters · " +
            bytes + " / " + preview.max_prompt_bytes + " bytes");
        }
        function changed() {
          ref = null;
          status.textContent = "";
          updatePrompt();
        }
        area.addEventListener("settingschange", () => {
          ref = null;
          if (!area.readOnly) {
            updatePrompt();
            status.textContent = "Review the prompt again before sending.";
          }
        });
        area.addEventListener("input", changed);
        destination.addEventListener("change", changed);
        updatePrompt();
        panel.replaceChildren(el("div", { class: "panel preview" },
          el("div", { class: "row heading" }, el("strong", {}, "Review AI request"),
            el("span", { class: "badge" }, preview.effective_sensitivity)),
          el("label", { class: "row" }, "AI destination", destination), description,
          preview.routing_warning && el("p", { class: "muted" }, preview.routing_warning),
          el("p", { class: "notice" }, el("strong", {}, "Known-name redaction"),
            " replaces recognized member and workspace names. Check for other details, including email addresses."),
          area, count,
          el("p", { class: "muted" }, "Approve and send generates a draft. Only Approve and save updates your note."),
          el("div", { class: "row" }, submit, cancel)));
      }
      showPreview(initial, initialVersion);
    } catch (err) {
      if (err.code === "assistant_off" && initialVersion === controls.version && controls.workspace === true) {
        controls.syncWorkspace(false);
      }
      status.textContent = err.message;
      edit.disabled = false;
      suggest.disabled = false;
    }
  });

  if (note.can_edit) {
    panel.append(el("div", { class: "row" }, edit, suggest));
  }
  return card;
}

boot();
