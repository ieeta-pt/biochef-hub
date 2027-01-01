# Studies registry

The studies registry keeps every study for its whole life: the draft, the invitations, the join requests, the versions, the acceptances, the workflows and the nodes' signed decisions. A study's life is in `docs/studies.md` of [biochef-infra](https://github.com/ieeta-pt/biochef-infra).

Members use it from the editor. The coordinator reads it to pass each node its documents, and passes the nodes' signed decisions back into it. Jobs and results stay with the coordinator. Agents never reach the registry.

Everything in it is signed by a member or a node, and kept exactly as it was signed. The editor reads each node's decision here and checks its signature against the site list itself, so a document the coordinator holds back shows as pending.

## Two APIs, one image

Both run from `infra/docker/dockerfile/studies.Dockerfile` and share one Postgres database.

| Command | Port | Who calls it | Where it runs |
|---|---|---|---|
| `python -m studies members` | 8080 | The editor, with the member's LS Login ID token, at `/api/v1` | Behind the central proxy |
| `python -m studies internal` | 8081, TLS | The coordinator, with its client certificate, at `/internal/v1` | On a network with the coordinator only |

`internal` brings the database up to date at start (`python -m studies migrate` does it alone). It is the only one that holds the key that signs the latest-version statements. Once an hour it deletes every study past its keep period. Both answer `GET /healthz`. Each one's OpenAPI document is at `/openapi.json`.

The coordinator and `internal` know each other by their certificates, with no authority in between: `internal` trusts only the coordinator's (`STUDIES_COORDINATOR_CERT_FILE`), and the coordinator only this one. A connection that shows another certificate, or none, ends before any request is read. To replace the coordinator's, put both in the file, restart, change the coordinator's, then take the old one out.

## The members' API

Every call carries the member's ID token from the editor's login, checked as the coordinator checks it: against the issuer's published keys, issued to the editor, still valid, with the login nonce, and never an access token. A member is named by `issuer#sub`.

| Route | Who |
|---|---|
| `GET /studies` | The studies the member proposed, joined or asked to join, each with its `name`, `starts_at` and `nodes` (from the latest version, or from the draft before there is one and for someone still waiting to be accepted) and `proposer_name` (the `name` in the proposer's binding token, or `null`) |
| `POST /studies` | Anyone: stores a signed draft and answers the study ID |
| `GET /studies/{id}/draft` | Who is in the study or waits to be accepted. Who holds an invitation opens it instead |
| `POST /studies/{id}/invitations` | The proposer: `{"email": "…", "role": "runs_jobs"}`, or `receives_results`. Answers `{invitation_id, expires_at, link, emailed}` (below) |
| `GET /studies/{id}/invitations` | The proposer: each with `invitation_id`, `email` (`null` once deleted), `role`, `state`, `sent_at`, `expires_at`, `used_at` and `join_request`, the digest of the join request of who used it, also after they send new keys. Never the secret |
| `DELETE /studies/{id}/invitations/{invitation_id}` | The proposer: cancels it. One used already answers 409: its join request is refused instead |
| `POST /studies/{id}/invitations/open` | Anyone logged in, with `{"secret": "…"}`: the draft, the role, `invited_by` (the name in the proposer's binding token, or `null`) and `expires_at`. It does not use the invitation |
| `POST /studies/{id}/invitations/decline` | Anyone logged in, with `{"secret": "…"}`: the invitation is declined, and the proposer sees it |
| `GET /invitations` | The invitations not used yet for the email in the caller's ID token, unless the token says `email_verified: false`: each study's `name` (or its goal), `invited_by` and `expires_at`. Neither the draft nor the secret |
| `POST /studies/{id}/join-requests` | `{"join_request": {…}, "secret": "…"}`: a join request signed with the person's own key, with an invitation's secret, which it uses up. Without a secret, only who has a join request in the study already, with the same role: new keys replace theirs, and the proposer looks again |
| `GET /studies/{id}/join-requests` | The proposer sees every one, with `left_at` (`null` for who is in the study), anyone else only their own |
| `DELETE /studies/{id}/join-requests/mine` | Withdraws one's own, while it is not accepted yet. It is deleted. A member who is in already answers 409: they leave instead |
| `POST /studies/{id}/join-requests/{digest}/accept`, `/refuse` | The proposer. A refused request is deleted. Refusing a member whom a version lists answers 409: a new version without them takes them out |
| `POST /studies/{id}/versions` | The proposer: a version they signed. What a later one does to the workflows and members is below |
| `POST /studies/{id}/end` | The proposer: the study's signed end, before the date of its version (below). 204 |
| `POST /studies/{id}/leave` | A member who was accepted, with no body: they leave (below). 204. The proposer answers 409: they end the study instead |
| `POST /studies/{id}/versions/{v}/acceptances` | Every member, those who only receive results too: their signed acceptance, and a sealed token for each node it names, if any |
| `POST /studies/{id}/workflows` | A member who runs jobs under that version: `{"study_version": v, "workflow": {...}}`, and optionally `about` and `ask` (below). `v` is the latest version: an older one answers 409, with the latest's number |
| `POST /studies/{id}/workflows/{digest}/ask` | A member who runs jobs under the workflow's version: asks its nodes to approve a workflow that was shared without asking, in the latest version that has it. Asking again does nothing. 409 once it is withdrawn or the study has ended |
| `POST /studies/{id}/workflows/{digest}/withdraw` | Whoever added it, or the proposer. It is withdrawn from every version that has it |
| `GET /studies/{id}` | The study's members: everything, with each node's decisions as the node signed them and the latest statement. Sealed tokens stay out. Each version also has `stored_at` and `end`, the study end that names it, or `null`, and each workflow `about`, `added_by` (the member name of who added it in that version, never their login, and `null` once they are no longer in the study), `added_at` and `asked_at` (`null` until its nodes are asked). A workflow is listed once for each version that has it, with what was decided on it in that version. The study's own `end` is its latest version's |

A study someone is not in answers 404, as one that doesn't exist does.

### Invitations

Nobody joins a study by knowing its ID: the proposer invites them by email. The registry makes a secret of 32 random bytes in base64url for each invitation and keeps only its SHA-256. The link is `<editor>/#/invite/<study_id>/<secret>`: the secret is after the `#`, so a browser opening the page sends it to no server. The link comes back only in the answer that makes the invitation, so the proposer can send it by hand if the email does not go.

An invitation works once, for its study and its role, for 7 days. Using it and keeping the join request happen in one transaction, so two join requests with one secret make one. When two things happen to it at once, such as using it and cancelling it, only the first counts. The same join request sent again with the secret it used answers the same digest and changes nothing, since the first answer may have been lost. A wrong secret, or one used, declined, cancelled or past its time, always answers 404, `this invitation is not valid`. Once the study has ended no invitation is made, and none is used: 409.

`state` is `sent`, `not_sent` (no mail server, or one that failed), `used`, `declined`, `expired` or `canceled`. At most 50 not used yet in a study, and 100 made by one person in 24 hours: 429 past that. The address is checked for its form and kept in lower case. It is deleted once the person who used the invitation is accepted or refused, once the invitation is declined or cancelled, and once its time is over, in the hourly pass that deletes ended studies. The invitation stays, without it.

The email is plain text in English, sent once the invitation is kept and with no transaction open. Sending takes at most 8 seconds in all, then the invitation is `not_sent`. The study's name (its goal, if it has none) and the inviter's go in on one line each, so nothing in them adds a header or a recipient.

### Sharing a workflow before asking its nodes

`about` is how the editor shows a workflow: `{"name": "…", "canvas": {…}}`, with the name as a study's (below) and the canvas a JSON object of at most 256 KiB in its RFC 8785 form, kept without being read. It is neither signed nor part of the workflow's digest, so the editor uses the canvas only if it gives the same digest as the workflow.

`ask` is `true` unless the body says otherwise, and then the workflow goes to its nodes as it always did. With `false` the workflow stays in the study for its members to see, and no node gets it until a member asks with `/ask`. The same workflow sent again to the same version answers its digest and keeps its first `about`; sent without `ask`, or with `true`, it is asked if it was not yet. `false` never takes a request back. A withdrawn workflow is not taken again: 409.

### A new version

The proposer signs each version after the first the same way, with `previous_digest` naming the latest. In the transaction that stores it:

- **Workflows.** Each workflow of the version before that was not withdrawn is in the new one too, with its `about`, who added it and when. Its nodes decide on it again, because an approval names the study version it is for, and what they decided in the version before stays with that version. No node is asked until a member asks (`/ask`), so `asked_at` starts as `null`.
- **Who is left out.** A member of the version before who is not in the new one leaves the study with it, as if they had left themselves (below), also if they made new keys since and the proposer accepted them: their join request is kept with `left_at`, since the versions that name them still need it. Someone who joined since the last version, and is not in the new one either, stays and waits for the next.

Until a node approves the new version, the one it approved before holds there, with its workflows.

### Ending a study, and leaving it

A study ends at the date of its latest version. Its proposer can end it sooner with a **study end** they sign with the draft's key (below), so that each node can tell the proposer ended it, and not the coordinator. From its `ends_at` on, the registry treats the study as ended, as it does at the version's date: it takes no workflow, request to the nodes, acceptance or invitation (409, `the study has ended`), keeps it for reading only, and deletes it `STUDIES_KEEP_ENDED_DAYS` days later. Ending it now cancels the invitations not used yet, and deletes their addresses. An end set for later leaves them valid until then.

An ended study can open again. Until it is deleted, the proposer may sign a new version with another date, which takes the study up again: nothing runs before its members accept it and each node approves it again. The study's `end` is then `null`, as the end was for the versions before. It stays beside the version it names, since a node that has not approved the new one still goes by it.

The checks on an end, in this order:

| What is wrong | Answer |
|---|---|
| Not the proposer | 403, `only the proposer ends the study` |
| Its form, another study, or another signature | 422 |
| The study has no version yet | 409, `the study has no version yet` |
| The same end again | 204, and nothing changes, also once the study has ended |
| `version` is not the latest | 409, with the latest's number |
| The study has ended | 409, `the study has ended` |
| `ends_at` is after the version's | 422, `a later end is a new version of the study` |
| `ends_at` is more than five minutes ago | 422 |
| An end for this version ends at the same time or earlier already | 409, `the study ends earlier already` |

Two ends at once are taken one after the other, so the earlier stays.

A member who was accepted can leave. Their join request is kept, with when they left: the versions that name them are signed, and a node that has not checked one yet still needs it, so `/joining` goes on giving it. For everything else they are not in the study any more: it leaves their `GET /studies`, each route of the study answers them as it answers anyone not in it, the workflows they added show `added_by` as `null`, and a new version that lists them is refused. The proposer can neither accept nor refuse their request (404). To come back they need a new invitation, also with the same keys: their old request, sent again with the secret it used or with none, answers 404, `this invitation is not valid`.

The versions do not change, since they are signed. Until there is one without them, nodes go on taking what they sign under the versions that name them.

## The coordinator's API

| Route | What |
|---|---|
| `GET /nodes/{node}/pending` | The versions and workflows the node has not decided, and the acceptances of those versions, in the shapes of the agent API's poll. A workflow only once its nodes were asked. `ends` holds the study ends as their proposers signed them (below) |
| `GET /nodes/{node}/studies/{id}/versions/{v}` | A version that names the node |
| `GET /nodes/{node}/studies/{id}/versions/{v}/acceptances` | The version's acceptances, each with this node's sealed token if it names one |
| `GET /nodes/{node}/studies/{id}/versions/{v}/joining` | The draft and the accepted join requests, for the node's own checks |
| `GET /nodes/{node}/workflows/{digest}` | A workflow in a version that names the node, once its nodes were asked |
| `POST /decisions` | A node's decision as the node sent it: `{decision_id, decision, signature}` |
| `GET /studies/{id}/statement` | The signed statement of the study's newest version |

Once a node approves a version, older versions it never decided leave its pending list, with their workflows, as the agent marks them superseded.

A study end goes to every node that a version up to the one it names names, not only to the nodes of the latest: a node left out of version 2 may still hold version 1 approved, and has to stop too. It goes on every poll, since a node takes the same end well, until the latest date among those versions has passed, when every node has stopped by itself.

A decision is kept only if it verifies with the node's signing key in the site list, read from the registry the list is published to and checked with the list's own public key. With no list in date, the answer is 503 and the coordinator tries again.

## Documents

Versions, acceptances, workflows and decisions have the shapes of `models.py` in [biochef-coordinator](https://github.com/ieeta-pt/biochef-coordinator), which agents read. Members sign with ES256 over the document's RFC 8785 form without its `signature`. Nodes sign with Ed25519.

**Draft** (`biochef.study-draft.v1`), signed by the proposer. The study ID is the SHA-256 of its RFC 8785 form, signature included.

```json
{"schema": "biochef.study-draft.v1", "name": "Rare variants", "goal": "…",
 "starts_at": "2027-01-04T09:00:00Z", "nodes": [{"node": "silo-a", "datasets": ["…"]}],
 "proposer": {"ls_aai_id": "…", "signing_key": {"crv": "P-256", "kty": "EC", "x": "…", "y": "…"},
              "result_key": "age1…", "binding_token": "…"},
 "created_at": "2026-12-18T10:00:00Z", "signature": {"alg": "ES256", "sig": "…"}}
```

A draft and a version may each have a `name` and a `starts_at`, and both are signed with the rest. The study's name is the latest version's, or the draft's if the version has none, and so is its start. A name is 1 to 200 characters on one line, with no spaces around it and no control or invisible characters (Unicode categories Cc, Cf, Zl and Zp), which could change the order it reads in. `starts_at` is a date with its zone, to be read only: no node holds to it.

**Join request** (`biochef.join-request.v1`), signed with the key it carries. `role` is `runs_jobs` or `receives_results`.

```json
{"schema": "biochef.join-request.v1", "study_id": "sha256:…", "role": "runs_jobs",
 "ls_aai_id": "…", "signing_key": {…}, "result_key": "age1…", "binding_token": "…",
 "at": "2026-12-18T10:05:00Z", "signature": {"alg": "ES256", "sig": "…"}}
```

**Study end** (`biochef.study-end.v1`), signed by the proposer with the draft's key. `version` is the study's latest version: the end holds for it and for those before it. A later version brings its own date. Without it, a node that took the end and then a new version could not tell which came first, and an ended study could never be made longer.

```json
{"schema": "biochef.study-end.v1", "study_id": "sha256:…", "version": 1,
 "ends_at": "2027-01-15T18:00:00Z", "at": "2027-01-15T18:00:00Z",
 "signature": {"alg": "ES256", "sig": "…"}}
```

**Statement** (`biochef.study-statement.v1`), signed by the registry with Ed25519 over its RFC 8785 form, base64url without padding. It is signed again once half its time has gone.

```json
{"schema": "biochef.study-statement.v1", "study_id": "sha256:…", "version": 2,
 "digest": "sha256:…", "signed_at": "2026-12-18T10:00:00Z", "expires_at": "2026-12-18T11:00:00Z"}
```

## What the registry checks

Nodes check everything again. These checks keep wrong documents out of what the editor shows.

- **Every document:** at most 64 levels of nested JSON. One with a few hundred could be kept but not sent back, and nobody could open the study again.
- **Drafts:** signed with the proposer's key, and the proposer's binding token ties those keys to the person calling. A name, if any, is one plain line.
- **Join requests:** for this study, with a valid invitation of the same role, or from someone with a join request there already and the same role; signed with the key they carry; and the binding token ties those keys to the person calling. Nobody files another person's keys.
- **Binding tokens:** signed by a trusted issuer, issued to the editor, their nonce the hash of the keys (`biochef.member-keys.v1`), about the person calling. Not their expiry: a binding token stays valid while its issuer still publishes the key that signed it.
- **Versions:** only from the proposer, signed with the draft's key, for this study, numbered one after the latest, `previous_digest` the latest one's digest, and never changed once kept. Each member is the proposer with the draft's keys, or someone whose join request was accepted with the same keys and role and who has not left.
- **Study ends:** as the table above gives.
- **Acceptances:** by the member themselves, signed with the key they joined with, for that version's digest, with one sealed token for each node it names, if any. Tokens and licences only for nodes the version names. A later one replaces an earlier one. None after the study ends.
- **Decisions:** signed by a node on the site list, about a version that names that node, or about a workflow of such a version. A decision on a workflow names that version by its digest (`study_digest`), because the same workflow can be in several studies, and in several versions of one. The same `decision_id` with other content is refused.

## Settings

Every variable starts with `STUDIES_`. `.env.example` lists them. Secrets come from files.

The invitation links open `STUDIES_EDITOR_URL`, or the first of `STUDIES_EDITOR_ORIGINS`; with neither, making an invitation answers 503. Emails go through `STUDIES_SMTP_HOST`, `STUDIES_SMTP_PORT`, `STUDIES_SMTP_TLS` (`starttls`, `tls` or `none`), `STUDIES_SMTP_USER` and `STUDIES_SMTP_PASSWORD_FILE`, from `STUDIES_MAIL_FROM`. With no host, invitations are made all the same, with `emailed: false`.

## Tests

```bash
cd hub
pip install -r requirements.txt -r studies/requirements.txt httpx2
python -m unittest tests.test_studies
```

They run on SQLite. With `STUDIES_TEST_DATABASE_URL=postgresql+psycopg://…` they run on that Postgres, which must be one for tests only: they empty its `public` schema first.
