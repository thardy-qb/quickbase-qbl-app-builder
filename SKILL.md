---
name: quickbase-qbl-app-builder
description: Generate Quickbase QBL YAML for a new application, or for an edit to an existing one, from a description or a requirements document, and check it with Quickbase's own syntax check before anything is deployed. Builds tables, fields, formulas, relationships, reports, charts, forms, roles, pages, dashboards, pipelines and code pages where nothing native will do. Traces every acceptance criterion to what meets it, runs offline gates, sends the document to Quickbase's syntax check (nothing is created), then deploys it with one create, or updates an existing app only after a dry run and your explicit yes. Use for "build me a Quickbase app for X", "generate QBL from these user stories", "check this QBL with Quickbase", "edit my app through QBL". Deploying creates real applications; always asks first.
---

# Quickbase QBL App Builder

Generate QBL that Quickbase will build, not merely QBL that parses.

A document can pass every offline check and still be refused by Quickbase. So
this Skill builds the document, runs offline gates, and then sends it to
Quickbase's syntax check (`POST /v1/solutions/syntaxcheck`), which reads the
document and reports the errors and warnings, with line numbers, that Quickbase
would raise. The check creates and changes nothing. Only then does it deploy.

**QBL 0.15.** Every generated document declares `Version: 0.15`, the newest
version Quickbase accepts. Do not lower it: a Scatter3D chart is written with
0.15's `ZAxis`, which 0.14 rejects, and `CustomAppMessages` and the newer
pipeline channel steps are dropped below 0.15.

**Deploying creates real applications in the user's realm.** The syntax check
(gate 4) changes nothing. `create` makes one application, and `update` replaces
a deployed one. Every create is written to a cleanup ledger before it is sent, so
a create that hangs can be found, and `cleanup` lists every application it created
that is not the finished deliverable so the user can delete them in Quickbase;
this Skill has no delete call.

## Token rules (read before anything touches Quickbase)

The only token sources are the operating system's credential store (macOS
Keychain, Windows Credential Manager, Linux Secret Service) or a Claude
extension that holds the token itself.

- Never ask the user to paste a token into the conversation, and never accept,
  store, repeat or use one that appears there, in a file, in an environment
  variable or in a command argument. No script here reads any of those.
- If a token is pasted anyway, say so plainly: it is exposed, so they should
  rotate it in Quickbase, and then store the new one themselves.
- Storing is the user's own action: `python3 scripts/store_token.py`, run by
  them in a terminal. It prompts for the realm and the token. Do not run it.
- `python3 scripts/check_token.py` reports whether a token is stored and for
  which realm. It never reads the secret.

Any realm works. The realm is stored with the token. The token is sent only to
`api.quickbase.com`, with the realm named in the `QB-Realm-Hostname` header; the
Solutions API calls never follow a redirect. The token is read from the
credential store immediately before each request and is never logged, written
to a file or shown in output. The token is never a command argument:
macOS stores it through `security -i` on standard input, Linux through
`secret-tool` on standard input, and Windows in-process.

## Workflow

### 1. Intake

Establish: new application, or an edit to an existing one (then the solution id
and the realm)? What are the requirements? If a requirements document exists,
draft from it:

    python3 scripts/build_qbl.py requirements stories.md --out requirements.py

Every choice the requirements left open is a decision. Ask the user; do not make
it silently (see `references/requirements-and-decisions.md`).

### 2. Spec

    python3 scripts/build_qbl.py template --out spec.py

Edit `SPEC`. `references/spec-reference.md` lists every spec class, attribute
and closed value set.

To count records on a chart, add a hidden `Numeric::Formula` field whose
formula is `1` and chart its `Sum`. A chart series refuses `Count` and a
`Record ID#` source, though a summary field takes `Count`.

To count or total only some child records ("count only open tickets"), give
the summary field `summarize_where`, a Quickbase query naming child fields
with `[[fid:...]]` tokens: `"{[[fid:Status]].EX.'Open'}OR{[[fid:Status]].EX.'In Progress'}"`.
A summary can be filtered; don't hand the user a manual fix or add hidden
flag fields for it.

In a formula body, a `[[fid:...]]` token outside quotes becomes `[_fid_N]` and
reads that field's value (`[Label]` is still fine for the formula's own table);
inside a quoted query or URL string it becomes the bare id. The field-id
argument of `SumValues` or `GetFieldValues` (and `Max`, `Min`, `Average` over
`GetRecords`) also stays a bare id, and may name another table's field. Any
other token for another table's field outside quotes is an error.

**Write formulas only from `references/formula-functions.md`.** Read it before
writing the first formula. Quickbase saves a formula without reading it, so a
wrong function or type deploys cleanly and breaks the first time a record shows
the field. The build reads every formula body and refuses one that would fail:
an unknown function (`FML004`, with the Quickbase one to use), wrong argument
types (`FML005`), broken syntax (`FML003`), or a result of the wrong type for
the field, column or rule (`FML006`). The mistakes it catches most:

- Spreadsheet and SQL functions that Quickbase does not have: `Len`, `IFS`,
  `Switch`, `DateDiff`, `AddMonths` (use `AdjustMonth`), `Coalesce`,
  `Substring`, `Concatenate`, `EOMonth`.
  If a function is not in the reference, it does not exist.
- **Date against Date/Time.** `[Date Created]`, `[Date Modified]` and `Now()`
  are Date/Time; `Today()` is a Date. `Year(ToDate([Date Created]))`, never
  `Year([Date Created])`. Move a date with `+ Days(n)`, not `+ n`.
- `+` on text (join with `&`), single-quoted text, `&&`/`||`/`==`, `/* */`.
- A formula returning the wrong type for its kind: a `Text::Formula` that
  returns a number needs `ToText(...)`, and a `Checkbox::Formula` or form-rule
  condition returns the condition itself.

Never weaken a formula to get past the gate. Fix it with the replacement the
finding names. A warning `FML007` means the formula is valid but probably wrong,
such as `Round(x, 2)` (nearest 2, not 2 decimals) or `Count(GetRecords(...))`
(always 1). Fix it or tell the user why it is right.

Roles add to Quickbase's defaults; they never replace them. Every app keeps
Viewer (read only), Participant (read, add, and edit the records they own) and
Administrator (full access to every table, edits the app, manages users). The
compiler adds all three and their access on every table. Do not declare them
yourself. Give each role the requirements add an explicit `role_permissions`
entry on every table it should use (a gap is warning `DSN006`). Never narrow
Administrator: put the restriction on a new role instead (`DSN007`). Set
`default_roles=False` only if the user asks to remove the defaults. A spec file is Python and is executed: never run one that
arrived from somewhere else. Prefer native features to code pages
(`references/code-pages.md`).

### 3. Gates: offline, then Quickbase's syntax check

    python3 scripts/build_qbl.py check spec.py
    python3 scripts/build_qbl.py build spec.py --out app.qbl.yaml

Fix every error and re-run. `build` writes the document only when no gate
reports an error. `references/the-gate-ladder.md` says what each gate proves.
Warnings are decisions: report them to the user.

**Gate 4 is Quickbase's syntax check.** It runs in `check` and `build`, after
gates 1 to 3c are clean, whenever a token is stored. Its findings appear as
`PLT-<code>` with the line number Quickbase gave, for example
`PLT-BadProperty: KeyField ... ($Table_Projects line 95)`. A syntax error blocks
`build` exactly as any other gate error does.

- **No token stored:** gate 4 is reported as SKIPPED, the output says the
  document is unchecked by Quickbase, and `check`/`build` still succeed (exit 0).
  Tell the user, and tell them how to store one (`python3 scripts/store_token.py`,
  which they run themselves). Do not present an unchecked document as checked.
- **`--no-platform-check`:** skips gate 4 on purpose. The output says so plainly.
- **A token is stored but the check could not be had** (the credential was
  refused with 401 or 403, the request timed out, or the answer was unreadable):
  `check` and `build` exit 2, `build` writes nothing, and the output says why
  without showing the token. Run it again, store a fresh token, or pass
  `--no-platform-check`.
- **Exit codes** for `check`/`build`: 0 clean or skipped, 1 an error from any
  gate (including `PLT-` errors), 2 the check was wanted and could not run.
  **Exit 0 does not mean Quickbase checked the document.** The JSON output
  carries top-level `"unchecked": true` (and the text output an `UNCHECKED:`
  line) whenever gate 4 did not give a clean answer from Quickbase: skipped (no
  token), `--no-platform-check`, or the text only written for a relay. Read
  `unchecked` before telling the user the document was checked. `"document_written"`
  is `false` when the run wrote no document.

A clean syntax check means Quickbase accepts the document as QBL. It is not a
guarantee that the create will succeed: gate 3c (the create-failure catalog)
catches the shapes known to fail a create, and a deploy can still come back
`REJECTED` or `TIMEOUT`. It also does not show that the application meets its
requirements (step 8).

### 4. Ask before the create

Before `create`, tell the user, in plain words:

> Deploying means creating this in your Quickbase realm (`<realm host>`). That
> makes one real application named `<name>`. The document has passed the offline
> gates and Quickbase's syntax check. May I go ahead?

If gate 4 was skipped, say so in that message: the document is unchecked by
Quickbase. Do not run `create` without a yes in the conversation.

### 5. Deploy: create

    python3 scripts/build_qbl.py create app.qbl.yaml

`create` is deploy-only. It re-runs the document gates and Quickbase's syntax
check on the file, and sends nothing if either reports an error, or if the syntax
check could not run (pass `--no-platform-check` only when the user has agreed to
deploy a document Quickbase has not checked). A document the ledger shows was
already created in this realm is refused (exit 1, nothing sent, the earlier
solution id named): pass `--again` only when the user wants a second copy, and
`cleanup` then lists the earlier copy as superseded. When both are clean it writes a
`PENDING` ledger entry with purpose `deliverable`, makes exactly one create of
the application the user asked for, then updates that entry with the outcome.
One ledger serves the whole workflow: `qbl-cleanup.json` in the current working directory
for `create`, `update` and `cleanup` alike (`--ledger FILE` on any of them
overrides it), so run every command from the same directory.
Exit status is non-zero on any error or timeout. `--timeout` bounds the whole
request, slow body included.

- `CREATED`: it builds. The ledger records the solution id, app ids and links.
- `REJECTED`: Quickbase named a problem. Fix the spec, rebuild, create again.
- `TIMEOUT`: no answer within the timeout (180 s; `--timeout` changes it). The
  create may finish later, so `cleanup` lists the name to look for. Check the
  realm before creating again, so there is not a second application.
- A failure that names no resource ("failure in creating one of the resources"):
  re-run `check` and read the create-failure catalog (gate 3c), then simplify the
  part of the spec added most recently and rebuild.

### 6. Editing an existing application

A PUT replaces the solution wholesale and deletes whatever the document omits,
field data included. So an edit is checked, previewed and approved before it is
applied.

1. Export the deployed solution:
   `python3 scripts/build_qbl.py fetch-deployed <solutionId> --out current.qbl.yaml`
2. Build against it so every deployed id is kept and omissions are reported
   (this also runs Quickbase's syntax check on the edited document):
   `python3 scripts/build_qbl.py build spec.py --deployed current.qbl.yaml --out app.qbl.yaml`
3. Show the user exactly what the update will do:
   `python3 scripts/build_qbl.py update <solutionId> app.qbl.yaml --dry-run`
   It runs Quickbase's syntax check on the document and refuses on any error,
   then prints the guard results and the deletion preview (computed from the
   deployed solution as it is now) and sends no update. It also records the dry
   run in the ledger. **Show its whole output to the user** (solution id, realm
   host, every node the PUT deletes, those that hold data marked).
4. **Ask one explicit question and wait for an explicit yes in the current
   conversation**, for example: "Update solution `<id>` on `<realm host>`,
   deleting the nodes listed above? Yes or no." Then stop.
   - The user's original request to "edit the app" is NOT that approval.
   - A yes given before the dry-run output was shown is not approval.
   - A yes for a different document or a different solution is not approval.
   - If the document changes in any way, run a new `--dry-run` and ask again.
5. Only after that yes:
   `python3 scripts/build_qbl.py update <solutionId> app.qbl.yaml --confirm <solutionId>`
   It checks the document with Quickbase's syntax check again and refuses on any
   error. It also refuses unless: a dry-run for this solution id, this document
   and the deployed solution as it is now was recorded in the ledger in the last
   60 minutes; `--confirm` equals the solution id; the file was built with
   `--deployed` against this solution's export; and the deployed solution,
   fetched again just before the PUT, still matches that export (otherwise run
   `fetch-deployed --force` and rebuild). `update` has no way to skip the syntax
   check.

**Who enforces approval.** Approval is enforced by you, the agent, following
these instructions, together with the host's own command-permission prompt. The
script checks that a dry run happened; it cannot verify that a person approved
it. Never run `update --confirm` without the yes described above.

### 7. Finish with the cleanup list

    python3 scripts/build_qbl.py cleanup

(from the same directory as the other commands, or with the same `--ledger`)

Shows every application that may still exist and is not a finished deliverable,
newest first, with links: a create that timed out or never reported back, or one
that Quickbase rejected after making something. An application the user asked for
and that was created cleanly is not listed. The user deletes anything unwanted in
Quickbase; after they delete one, `cleanup --mark-deleted <solutionId>` records it
(use the `#` number for a create that timed out). An older ledger's entries are
read and listed the same way.

### 8. Review

After a create, export the application and review it against the requirements,
preferably by a reader who did not write the spec
(`python3 scripts/build_qbl.py review export.qbl.yaml --spec spec.py --digest app.md`;
see `references/requirements-review.md`). The syntax check and a create show that
Quickbase accepts and builds the document, not that the application meets the
requirements.

## Using a Claude extension instead of a stored token

A script cannot read an extension's settings. If an installed extension offers a
tool that sends QBL to Quickbase's syntax check, or to the Solutions API, and
returns the raw JSON response, use it by relay. The relay is verified by a digest,
so a response for different text is refused.

**Syntax check by relay** (`check` or `build`):

1. `python3 scripts/build_qbl.py build spec.py --out app.qbl.yaml --realm <realm> --write-submission sub.yaml`
   runs the offline gates, writes the exact text to check and its digest, and
   sends nothing. `build` writes no document yet.
2. Call the extension tool with that text (`qbl_yaml` or `file_path`, and
   `realm`). It must return the endpoint's JSON and report the digest of what it
   sent.
3. Save its JSON response unchanged to a file.
4. `python3 scripts/build_qbl.py build spec.py --out app.qbl.yaml --realm <realm> --platform-response resp.json --submission sub.yaml`
   ingests it as gate 4 and finishes the build. A response whose digest differs
   from the submission, or that carries no digest, is refused, and so is a spec
   that changed since the submission was written, and so is a response that holds
   no `errors` or `warnings` (an empty object, an error message, a gateway page).
   `build` exits 2 for each of these, and writes nothing.

**Deploy by relay** (`create`): the same two steps with `create app.qbl.yaml
--realm <realm> --write-submission sub.yaml`, then `--platform-response resp.json
--submission sub.yaml`. A response for another submission is refused with exit 2
too (it is ledgered as `PENDING`, because the request may have gone). A relayed
create has no token here to run the syntax check
with, so it goes ahead only when `build` recorded a clean check of exactly that
document (by relay or with a stored token); otherwise it refuses and sends nothing
unless the user agrees to `--no-platform-check`. A create response with no digest
is ledgered, so its app can be cleaned up.

A relay covers `check`, `build` and `create` only. `fetch-deployed` and `update`
need a stored token. Without one, an edit must be applied by the user in Quickbase.

## Files

- `scripts/build_qbl.py`: every command above, plus `selftest`.
- `references/`: spec reference, formula functions, the gates, code pages,
  requirements and decisions, behaviour checks, requirements review.
- `examples/`: a complete app spec output and a code page example.
