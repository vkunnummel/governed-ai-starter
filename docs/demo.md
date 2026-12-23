# Try consent withdrawal in Workspace Notes

Run `python3 deploy/scripts/demo.py` from the repository root in an interactive terminal. Use Bash, Python 3.10+ and a local Docker Engine or Docker Desktop Unix socket with Compose 2.24.4+. The initial build downloads images and Python dependencies. Use synthetic data only.

The launcher creates a separate Compose project with temporary keys, a new database and a loopback port. It ignores the checkout’s `.env` and uses the `dev-ai` mock. Keep the terminal open. To keep your own data across runs, use the [persistent setup](../README.md#persistent-development-setup) instead.

## Read the terminal evidence

The launcher first exercises **Launch checklist** through the HTTP API. The mock keeps a count of completion requests in memory. Preview and health checks do not increment it.

| Check | Expected result | Total mock calls |
| --- | --- | ---: |
| Casey has yet to grant consent | Alex cannot preview the shared note | 0 |
| Casey grants consent | Alex sees the redacted text and destination | 0 |
| Casey withdraws consent | Sending the reviewed request fails | 0 |
| Casey grants again and Alex approves a new preview | A draft appears, note remains at revision 1 | 1 |
| Alex explicitly saves | Revision 2 and a shared request ID for send, draft and save in the activity export | 1 |
| A user in Harbor tries to access Northstar | List, search, direct read, edit, trash, AI and export checks show no access | 1 |

## Repeat it in the browser

1. Open the printed URL in a normal window and a private window so the sessions stay separate. Sign in to **Northstar** as `alex` in the first and `casey` in the second. Use the printed workspace UUID and temporary passphrase for both.
2. As Alex, choose **Suggest action items** on **Pilot launch**. Casey’s consent is off. Expect a denial. Type `c` and press Enter in the terminal to check the count. It starts at **1** from the automated run.
3. As Casey, choose **Toggle my consent** and wait for **My consent: ON**. As Alex, retry the suggestion. Check the **Development mock** destination. The prompt replaces the two names with `[MEMBER]` and `[WORKSPACE]`. The address `person@example.org` remains. Known-name redaction can miss sensitive details.
4. Switch Casey’s consent off. As Alex, click **Approve and send**. The app refuses the request. Check the count again. It should still be **1**.
5. Turn Casey’s consent on. As Alex, click **Review changes**, review the new preview, then **Approve and send**. The count reaches **2**. The saved note still shows revision 1.
6. While Alex reviews the proposal, have Casey **Edit note** and **Save changes**. Alex’s **Approve and save** now shows a conflict. Choose **Review latest with draft**, check the merged proposal and save again. The note reaches revision 3 with Casey’s edit and the reviewed draft. This costs no extra model call.
7. Sign out and sign in as `alex` using the **Harbor** UUID. Neither Northstar note should be visible. Press Enter at the empty terminal prompt to tear down the temporary project.

If the process is forcibly killed, look up the exact `notesdemo_…` project printed at startup. Verify its containers with `docker compose -p PROJECT --profile dev-ai ps` before using `docker compose -p PROJECT --profile dev-ai down --volumes` from the checkout. Replace `PROJECT` with that exact disposable name. This deletes the project's database. Never use your persistent project name.

## Automated checks

```bash
python3 deploy/scripts/demo.py --check
python3 deploy/scripts/demo.py --check --browser
python3 deploy/scripts/demo.py --check --upgrade
```

Each command creates a separate project and tears it down on exit. The first runs the six API checks. The browser variant simulates failed consent reads and writes, checks that changing AI settings preserves open edits and drafts, and exercises the two-editor conflict. It verifies one additional mock call. Install Playwright and its Chromium build in the same Python environment as the launcher using the [CI commands](../.github/workflows/ci.yml).

The upgrade variant applies only the baseline migrations (`core_0001` and `starter_0001`), seeds an encrypted note, legacy trash entry and pre-upgrade consent grant, and then upgrades to both current migration heads. It verifies that the legacy grant needs renewal, trash restores, and both notes remain editable while AI stays blocked until consent history is established. The six checks then run on new notes.

The mock exercises policy and transport. For real deployments, review [destination approval](ai-destinations.md) and [operational limits](operations.md), including process-local budget and replay state.
