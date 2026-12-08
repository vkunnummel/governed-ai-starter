// Minimal zero-build, CSP-strict smoke client (no innerHTML, no inline scripts).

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
  if (!res.ok) throw new Error(data?.error?.message || `HTTP ${res.status}`);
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

async function renderWorkspace(me) {
  const [{ notes }, consentsRes] = await Promise.all([
    api("GET", "/api/v1/notes"),
    api("GET", "/api/v1/me/ai-consent").catch(() => ({ consents: [] })),
  ]);
  const assistConsent = (consentsRes.consents || []).find((c) => c.scope === "ai_assistant") || { granted: false };

  const title = el("input", { placeholder: "Note title", required: true });
  const body = el("textarea", { placeholder: "Encrypted note body..." });
  const vis = el("select", {},
    el("option", { value: "private" }, "Private (personal)"),
    el("option", { value: "shared" }, "Shared (requires unanimous consent)"),
    el("option", { value: "restricted" }, "Restricted (floor-locked to regional/local AI)"));
  const notice = el("p", { class: "muted" });

  const header = el("section", { class: "card" },
    el("div", { class: "row" },
      el("strong", {}, `${me.group_name} · ${me.display_name} (${me.role})`),
      el("span", { class: "badge" }, `Workspace ID: ${me.group_id}`),
      el("span", { class: "badge" }, `AI switch: ${me.switches?.assistant_enabled ? "ON" : "OFF"}`),
      el("span", { class: "badge" }, `My consent: ${assistConsent.granted ? "ON" : "OFF"}`),
      el("button", {
        type: "button",
        onclick: async () => {
          await api("PUT", "/api/v1/settings", { switches: { assistant_enabled: !me.switches?.assistant_enabled } });
          await boot();
        },
      }, "Toggle workspace AI"),
      el("button", {
        type: "button",
        onclick: async () => {
          await api("PUT", "/api/v1/me/ai-consent", { scope: "ai_assistant", granted: !assistConsent.granted });
          await boot();
        },
      }, "Toggle my consent"),
      el("button", {
        type: "button",
        onclick: async () => {
          await api("DELETE", "/api/v1/session");
          renderAuth("Signed out.", me.group_id);
        },
      }, "Sign out")));

  const form = el("form", {
    class: "card",
    onsubmit: async (e) => {
      e.preventDefault();
      try {
        await api("POST", "/api/v1/notes", { title: title.value, body: body.value, visibility: vis.value });
        await boot();
      } catch (err) {
        notice.textContent = err.message;
      }
    },
  },
    el("h2", {}, "New encrypted note"),
    title, body,
    el("div", { class: "row" }, vis, el("button", { type: "submit", class: "primary" }, "Save note")),
    notice);

  const noteCards = notes.map((note) => {
    const aiHost = el("div", { class: "row" });
    const suggestBtn = el("button", {
      type: "button",
      onclick: async () => {
        try {
          const prev = await api("POST", `/api/v1/notes/${note.id}/assistant/actions/preview`);
          const promptArea = el("textarea", {});
          promptArea.value = prev.preview_text;
          const runBtn = el("button", {
            type: "button",
            class: "primary",
            onclick: async () => {
              try {
                const res = await api("POST", `/api/v1/notes/${note.id}/assistant/actions/execute`, {
                  prompt_text: promptArea.value,
                });
                const items = res.draft?.action_items || [];
                const list = el("ul", {}, items.map((item) => el("li", {}, item)));
                const applyBtn = el("button", {
                  type: "button",
                  class: "primary",
                  onclick: async () => {
                    const nextBody = `${note.body}\n\nAction items:\n${items.map((x) => `- ${x}`).join("\n")}`.trim();
                    await api("PATCH", `/api/v1/notes/${note.id}`, { body: nextBody });
                    await boot();
                  },
                }, "Append approved draft to note");
                aiHost.replaceChildren(el("div", {}, el("p", { class: "muted" }, `Draft via ${res.backend_id} (${res.effective_sensitivity}):`), list, applyBtn));
              } catch (err) {
                aiHost.replaceChildren(el("p", { class: "muted" }, err.message));
              }
            },
          }, "Generate draft");
          aiHost.replaceChildren(el("div", {},
            el("p", { class: "muted" }, `Preview (${prev.effective_sensitivity} · routes: ${prev.allowed_backends.join(", ")}):`),
            promptArea, runBtn));
        } catch (err) {
          aiHost.replaceChildren(el("p", { class: "muted" }, err.message));
        }
      },
    }, "Suggest action items");

    aiHost.append(suggestBtn);
    return el("article", { class: "card" },
      el("div", { class: "row" }, el("strong", {}, note.title), el("span", { class: "badge" }, note.visibility)),
      el("p", {}, note.body || "(empty)"),
      aiHost);
  });

  root.replaceChildren(header, form, ...noteCards);
}

boot();
