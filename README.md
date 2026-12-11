# Quickbase QBL App Builder

An open-source Claude Skill that generates Quickbase QBL from a description or
a requirements document, checks it with Quickbase's syntax check, and deploys it
to your own realm after you approve.

This Skill:

- builds the document and runs offline gates (requirements traceability, design
  review, schema, references, formulas, behaviour, a catalog of known create
  failures);
- sends the document to Quickbase's syntax check
  (`POST /v1/solutions/syntaxcheck`), which reads it and creates nothing, and
  reports Quickbase's errors and warnings with line numbers (`PLT-<code>`);
- deploys it with one create through the Quickbase Solutions API and reads the
  answer, recording the call in a cleanup ledger with a link to the app;
- for an edit, checks the document, shows a dry-run preview of every deletion,
  and updates the deployed application only after you approve.

A clean syntax check means Quickbase accepts the document as QBL. It is not a
guarantee that the create succeeds.

**Deploying makes a real application in your realm, and updating replaces one.**
The syntax check changes nothing. There is no delete call in this Skill: you
delete anything you do not want in Quickbase.

## Install

Upload the folder (or the zip) as a Skill in Claude. Python 3.9 or later is the
only requirement; the QBL library is in `scripts/qblparser/`, and PyYAML is
bundled under `scripts/vendor/`.

## Token setup

The only token source is your operating system's credential store (macOS
Keychain, Windows Credential Manager, Linux Secret Service), or a Claude
extension that holds the token. Run this yourself in a terminal:

    python3 scripts/store_token.py

It prompts for your realm (`myrealm` or `myrealm.quickbase.com`) and then for the
token, twice, without echo. There is no environment variable, file, argument or
pipe route, and the Skill will not accept a token pasted into a chat. If you
pasted one, rotate it in Quickbase. The token never appears in a command's
arguments: macOS reads it from standard input of `security -i`, Linux from
`secret-tool`, and Windows in-process.

    python3 scripts/store_token.py --where     # which store, which realm
    python3 scripts/store_token.py --remove    # delete it
    python3 scripts/check_token.py             # presence only; never reads it

## Workflow

Ask Claude to build an application. It follows `SKILL.md`. The commands are in
`scripts/build_qbl.py`:

    template, requirements, check, build, create, fetch-deployed,
    update, cleanup, review, selftest

In short: draft requirements, write a spec, pass the offline gates and
Quickbase's syntax check, ask your permission, create, and finish with the
cleanup list.

With a stored token, `check` and `build` run the syntax check. With none, the
check is reported as skipped and the document as unchecked by Quickbase;
`--no-platform-check` skips it on purpose. `create` and `update` refuse on
syntax errors, and `update` has no way to skip the check. Without a credential
store (for example Claude Desktop with an extension), `check`, `build` and
`create` take `--write-submission FILE` and `--platform-response FILE
--submission FILE` to relay the call, verified by a digest.

### Approval to update an existing application

An update replaces a deployed solution and deletes whatever the document omits.
The agent must run `update ... --dry-run`, show you the output, and wait for your
explicit yes in the conversation before running `update ... --confirm`. Approval
is enforced by the agent following the Skill's instructions, together with your
host's own command-permission prompt. The script checks that a dry run was
recorded in the last 60 minutes for the same solution, document and deployed
export; it cannot verify that a person approved it.

## Cleanup

The cleanup ledger is `qbl-cleanup.json` in the current directory for every
command (`--ledger` overrides). `python3 scripts/build_qbl.py cleanup` lists
every application that may still exist and is not a finished deliverable (a
create that timed out or never reported back), newest first, with links. After
you delete one in Quickbase, `cleanup --mark-deleted <solutionId>` records it.

## Layout

    SKILL.md        Instructions the agent follows
    scripts/        build_qbl.py and the Quickbase client scripts, the QBL
                    library (qblparser/) and bundled PyYAML (vendor/)
    references/     Spec reference, gates, code pages, requirements and
                    behaviour checks
    examples/       A complete example application and a code page
    tests/          Unit tests, which need no network

## Tests

From this folder, with no network:

    python3 -I -S -m unittest discover -s tests

## Licence

MIT. See `LICENSE` and `NOTICE`.
