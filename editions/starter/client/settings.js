// Keep each setting independent so a failed read never implies consent was withdrawn.
export function aiControls(me, { root, el, button, api }) {
  const panel = el("div", { class: "panel" });
  let setWorkspace = (value) => { state.workspace = value; };
  const state = {
    panel,
    version: 0,
    workspace: me.switches?.assistant_enabled,
    consent: null,
    syncWorkspace: (value) => {
      if (state.workspace === value) return;
      setWorkspace(value);
      if (!value && panel.isConnected) invalidate();
    },
  };
  function invalidate() {
    state.version++;
    for (const area of root.querySelectorAll(".preview textarea")) {
      area.dispatchEvent(new Event("settingschange"));
    }
  }

  function setting(key, label, toggle, retry, disable, read, write) {
    const row = el("div", { class: "row" });
    const badge = el("span", { class: "badge", role: "status" });
    panel.append(row);
    function display(value) {
      state[key] = value;
      badge.textContent = label + (value ? "ON" : "OFF");
      row.replaceChildren(badge, button(toggle, () => refresh(!value)));
    }
    async function refresh(next) {
      const writing = next !== undefined;
      state[key] = null;
      badge.textContent = label + (writing ? "Saving…" : "Checking…");
      row.replaceChildren(badge);
      if (writing) invalidate();
      try {
        const value = await (writing ? write(next) : read());
        if (typeof value !== "boolean" || (writing && value !== next)) throw new Error();
        display(value);
      } catch {
        badge.textContent = label + "Unknown";
        row.replaceChildren(badge, button(retry, () => refresh()), button(disable, () => refresh(false)),
          el("p", { class: "muted", role: "alert" }, writing ?
            "Could not confirm the change. Check the current setting or turn it off again." :
            "Could not load this setting. It may still be on."));
      } finally {
        if (panel.isConnected) invalidate();
      }
    }
    if (typeof state[key] === "boolean") display(state[key]);
    else refresh();
    return display;
  }

  if (me.permissions.includes("manage_settings")) {
    setWorkspace = setting("workspace", "AI switch: ", "Toggle workspace AI", "Retry workspace AI", "Disable workspace AI",
      async () => (await api("GET", "/api/v1/me")).switches.assistant_enabled,
      async (value) => (await api("PUT", "/api/v1/settings", { switches: { assistant_enabled: value } })).switches.assistant_enabled);
  }
  if (me.permissions.includes("use_assistant")) {
    const path = "/api/v1/me/ai-consent";
    const scope = "ai_assistant";
    setting("consent", "My consent: ", "Toggle my consent", "Retry consent", "Withdraw consent",
      async () => (await api("GET", path)).consents.find((c) => c.scope === scope)?.granted,
      async (granted) => (await api("PUT", path, { scope, granted })).granted);
  }
  if (me.permissions.includes("use_assistant") && !me.assistant_available) {
    panel.append(el("p", { class: "muted", role: "status" },
      "AI drafts are unavailable. You can still edit and save notes. Retry a preview or reload to check again."));
  }
  return state;
}
