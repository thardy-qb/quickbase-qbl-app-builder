# The gates, and why the order matters

Each gate sees what the ones before it cannot, so they run in this order and a
failure at one is fixed before the next is read.

| Gate | Command | What it proves | What it cannot see |
| --- | --- | --- | --- |
| 1 compile | `check`, `build` | The spec is expressible: every name resolves, every closed value is one the builder can emit | Whether Quickbase will build the result |
| 1a requirements | `check`, `build` | Every acceptance criterion names what meets it, or says why not and who agreed; every choice a person did not make is confirmed (`REQ*`, `DEC*`) | Whether what meets a criterion does so correctly |
| 1b design | `check`, `build` | The data model is one an application should have (`DSN*`) | Anything about the platform |
| 1c code pages | `check`, `build` | Each code page clears the rules it must (`CPG*`); it is pattern matching over source, not a security review | What the code does when it runs |
| 2 offline | `check`, `build`, `create` | Schema, references, values, structure and formulas are well-formed (`SCH*`, `REF*`, `VAL*`, `STR*`, `FML*`) | Whether a formula means what you intend |
| 3 conformance | `check`, `build`, `create` | Every node type is one Quickbase supports in a solution create (`GEN001`, `GEN003`) | Combinations of nodes |
| 3b behaviour | `check`, `build`, `create` | No step writes nothing, no state is set by nothing, no send repeats (`BHV*`) | Runtime data |
| 3c create catalog | `check`, `build`, `create` | The document matches none of the shapes a create is known to fail on | New failures |
| 4 syntax check | `check`, `build`, `create`, `update` | Quickbase's own syntax check accepts the document and reports its errors and warnings with line numbers (`PLT-*`); it creates nothing | Whether the create will succeed, or whether the application meets its requirements |
| 5 deploy | `create`, `update` | Quickbase builds the document (create) or applies it over a deployed solution (update) | Whether the application meets its requirements |

## Gate 4 is Quickbase's answer, and it changes nothing

Gate 4 runs when a token is stored. With none it is reported as skipped and the
document is unchecked by Quickbase; `--no-platform-check` skips it on purpose. A
clean gate 4 means Quickbase accepts the document as QBL. It is not a guarantee
that the create succeeds: gate 3c still catches the shapes a create is known to
fail on, and a deploy can come back `REJECTED` or `TIMEOUT`. Treat a clean gate 4
as "Quickbase reads it", never as "it works": the requirements review
(`requirements-review.md`) and a test against real records are what show that.

## Reading the outcomes of a create

- `CREATED` with no errors: it builds. The ledger records the solution id, the
  app ids and a link to each.
- `REJECTED`: Quickbase answered with errors. They are listed as findings,
  grouped by code. Fix the spec and rebuild.
- `TIMEOUT`: no answer within the timeout. This is an outcome, not an
  exception: the create may still finish on the server later, so look for an
  application with that exact name before creating again.
- `ERROR`: no readable answer. An application may exist; check by name.
- A message that names no resource ("failure in creating one of the resources"):
  re-run `check`, read the create-failure catalog (3c), and simplify the part of
  the spec added most recently.

## Updating a deployed application

A PUT replaces the solution wholesale and deletes whatever the document omits,
including the data in omitted fields. So:

1. Fetch the export (`fetch-deployed`) and build with `--deployed`, which keeps
   every deployed id and reports each node the document would delete.
2. Run `update <solutionId> <document> --dry-run`. It runs gate 4 on the
   document, refuses on any error, and prints the deletion preview.
3. Ask the user, naming the solution id, the realm and the deletions.
4. Update with `--confirm <solutionId>`. Gate 4 runs again just before the PUT.
