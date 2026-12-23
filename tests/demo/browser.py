"""Exercise the two-editor workflow with the temporary login supplied by demo.py."""

import argparse
import json
import os
import sys

from playwright.sync_api import expect, sync_playwright


def click(scope, label):
    scope.get_by_role("button", name=label, exact=True).click()


def login(browser, session, name, width, errors):
    page = browser.new_page(viewport={"width": width, "height": 940}, color_scheme="light")
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(session["base"])
    for field, value in [("Workspace UUID", session["group_id"]), ("Username", name),
                         ("Passphrase", session["passphrase"])]:
        page.get_by_placeholder(field, exact=True).fill(value)
    click(page, "Sign in")
    note = page.locator("article").filter(has=page.get_by_text("Pilot launch", exact=True))
    expect(note).to_be_visible()
    return page, note


def check_consent_errors(owner, note, session):
    url = session["base"] + "/api/v1/me/ai-consent"

    def fail_once():
        owner.route(url, lambda route: route.fulfill(status=503, json={}), times=1)

    def actual_grant():
        records = owner.request.get(url).json()["consents"]
        return next(row["granted"] for row in records if row["scope"] == "ai_assistant")

    expect(owner.get_by_text("My consent: ON")).to_be_visible()
    fail_once()
    owner.reload()
    expect(owner.get_by_text("My consent: Unknown")).to_be_visible()
    expect(owner.get_by_text("My consent: OFF")).to_have_count(0)
    assert actual_grant() is True
    expect(note.get_by_role("button", name="Suggest action items")).to_be_visible()
    click(owner, "Retry consent")
    expect(owner.get_by_text("My consent: ON")).to_be_visible()
    fail_once()
    click(owner, "Toggle my consent")
    expect(owner.get_by_text("Could not confirm the change", exact=False)).to_be_visible()
    expect(owner.get_by_text("My consent: Unknown")).to_be_visible()
    assert actual_grant() is True
    click(owner, "Withdraw consent")
    expect(owner.get_by_text("My consent: OFF")).to_be_visible()
    assert actual_grant() is False
    click(owner, "Toggle my consent")
    expect(owner.get_by_text("My consent: ON")).to_be_visible()


def check_open_editors(owner, note):
    title = owner.get_by_placeholder("Note title")
    body = owner.get_by_placeholder("Encrypted note body...")
    title.fill("Unsubmitted title")
    body.fill("Unsubmitted body")
    second = owner.locator("article").filter(has=owner.get_by_text("Launch checklist", exact=True))
    click(second, "Edit note")
    edit = second.get_by_label("Proposed note")
    edit.fill("Unsubmitted changes")
    prompt = note.get_by_label("Prompt preview")
    text = prompt.input_value()
    click(owner, "Toggle my consent")
    expect(owner.get_by_text("My consent: OFF")).to_be_visible()
    expect(note.get_by_role("button", name="Review changes")).to_be_disabled()
    expect(prompt).to_have_value(text)
    prompt.fill("My unsent prompt")
    click(owner, "Toggle my consent")
    expect(owner.get_by_text("My consent: ON")).to_be_visible()
    expect(prompt).to_have_value("My unsent prompt")
    expect(title).to_have_value("Unsubmitted title")
    expect(body).to_have_value("Unsubmitted body")
    expect(edit).to_have_value("Unsubmitted changes")
    prompt.fill(text)
    click(note, "Review changes")
    expect(note.get_by_role("button", name="Approve and send")).to_be_visible()


def verify(browser, session, screenshot):
    errors = []
    owner, note = login(browser, session, "alex", 940, errors)
    editor, other = login(browser, session, "casey", 390, errors)
    check_consent_errors(owner, note, session)
    denied = "AI requires consent from all participants who can grant it."

    def consent(state):
        click(editor, "Toggle my consent")
        expect(editor.get_by_text("My consent: " + state)).to_be_visible()

    click(note, "Suggest action items")
    expect(note.get_by_text(denied)).to_be_visible()
    consent("ON")
    click(note, "Suggest action items")
    prompt = note.get_by_label("Prompt preview")
    expect(prompt).to_be_visible()
    assert "[MEMBER] will review the [WORKSPACE]" in prompt.input_value()
    assert "person@example.org" in prompt.input_value()
    expect(note.get_by_label("AI destination")).to_have_value("regional_strict_default")
    expect(note.get_by_text("Development mock", exact=False).filter(visible=True)).to_be_visible()
    if screenshot:
        owner.mouse.move(0, 0)
        note.screenshot(path=screenshot, animations="disabled")

    check_open_editors(owner, note)
    consent("OFF")
    click(note, "Approve and send")
    expect(note.get_by_text(denied)).to_be_visible()
    consent("ON")
    click(note, "Review changes")
    click(note, "Approve and send")
    expect(note.get_by_label("Original draft")).to_be_visible()
    expect(note.get_by_text("shared · revision 1")).to_be_visible()
    proposal = note.get_by_label("Proposed note")
    draft = note.get_by_label("Original draft").input_value()
    proposal.fill(proposal.input_value() + "\nMy adjustment")
    original = proposal.input_value()
    assert "Action items:" in original

    owner.route("**/api/v1/settings", lambda route: route.fulfill(status=503, json={}), times=1)
    click(owner, "Toggle workspace AI")
    expect(owner.get_by_text("AI switch: Unknown")).to_be_visible()
    expect(proposal).to_have_value(original)
    click(owner, "Disable workspace AI")
    expect(owner.get_by_text("AI switch: OFF")).to_be_visible()
    expect(note.get_by_label("Original draft")).to_have_value(draft)
    expect(proposal).to_have_value(original)

    click(other, "Edit note")
    other.get_by_label("Proposed note").fill("A newer edit")
    click(other, "Save changes")
    expect(other.get_by_text("A newer edit", exact=True)).to_be_visible()
    assert editor.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    click(note, "Approve and save")
    expect(note.get_by_text("A newer edit", exact=True)).to_be_visible()
    expect(proposal).to_have_value(original)
    expect(note.get_by_role("button", name="Approve and save")).to_be_disabled()
    click(note, "Review latest with draft")
    merged = proposal.input_value()
    assert merged.startswith("A newer edit\n\nAction items:")
    click(owner, "Toggle workspace AI")
    expect(owner.get_by_text("AI switch: ON")).to_be_visible()
    expect(proposal).to_have_value(merged)
    assert note.locator("details").inner_text().endswith(original)
    click(note, "Approve and save")
    expect(note.get_by_text("shared · revision 3")).to_be_visible()
    editor.reload()
    expect(other.locator(".note-body")).to_have_text(merged)

    # Stale switch recovery: OFF -> ON on preview, and ON -> OFF on execute and preview.
    click(owner, "Toggle workspace AI")
    expect(owner.get_by_text("AI switch: OFF")).to_be_visible()
    editor.reload()
    expect(editor.get_by_text("AI switch: OFF")).to_be_visible()
    expect(editor.get_by_text("My consent: ON")).to_be_visible()
    click(owner, "Toggle workspace AI")
    expect(owner.get_by_text("AI switch: ON")).to_be_visible()
    click(other, "Suggest action items")
    expect(editor.get_by_text("AI switch: ON")).to_be_visible()
    expect(other.get_by_label("Prompt preview")).to_be_visible()
    expect(other.get_by_role("button", name="Approve and send")).to_be_enabled()
    click(owner, "Toggle workspace AI")
    expect(owner.get_by_text("AI switch: OFF")).to_be_visible()
    click(other, "Approve and send")
    expect(editor.get_by_text("AI switch: OFF")).to_be_visible()
    expect(other.get_by_text("AI assistant is switched off for this workspace")).to_be_visible()
    expect(other.get_by_role("button", name="Review changes")).to_be_disabled()
    click(other, "Cancel and reload")
    click(owner, "Toggle workspace AI")
    expect(owner.get_by_text("AI switch: ON")).to_be_visible()
    editor.reload()
    expect(editor.get_by_text("AI switch: ON")).to_be_visible()
    expect(editor.get_by_text("My consent: ON")).to_be_visible()
    click(owner, "Toggle workspace AI")
    expect(owner.get_by_text("AI switch: OFF")).to_be_visible()
    click(other, "Suggest action items")
    expect(editor.get_by_text("AI switch: OFF")).to_be_visible()
    expect(other.get_by_text("AI assistant is switched off for this workspace")).to_be_visible()
    click(owner, "Toggle workspace AI")
    expect(owner.get_by_text("AI switch: ON")).to_be_visible()

    assert not errors, errors
    print("Browser passed · consent rechecked, concurrent edit preserved, reviewed draft saved at revision 3")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshot")
    args = parser.parse_args()
    with sync_playwright() as pw:
        chromium = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_EXECUTABLE"))
        verify(chromium, json.load(sys.stdin), args.screenshot)
        chromium.close()
