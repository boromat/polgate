# HANDOFF: implementation status and next steps

Status: steps 1-12 are done and tested. The masking engine that steps 3-5 and 12 built lived here as
`piianon/` and is now a library of its own, [polanon](https://github.com/boromat/polanon), which the
hub installs from PyPI, now at 0.7.1 or later. Version 0.1.0 was released on 2026-11-03: the
repository is public and the image is on GitHub Container Registry. Version 0.2.0, dated
2026-11-13, adds the search in long attachments, `start.bat` to run the hub on Windows and a leak
evaluation that measures what reaches the provider, requires polanon 0.3.3, which fixed every leak
that evaluation found, and fixes everything a review of the whole project found (see *0.2.0*).
Version 0.3.0, dated 2026-11-17, adds stage B, the company knowledge base, answers data subject
requests from the admin panel, restores names in the case the answer needs and requires polanon
0.3.9 (see *0.3.0*). Version 0.4.0, dated 2026-11-17, redesigns the interface: a chat with nothing
above it, pinned conversations, Markdown answers, a phone layout, an admin panel that says what it
did, and the Docker image started in one command (see step 7 and the changelog). Version 0.4.1,
dated 2026-11-18, requires polanon 0.4.0 and reads its tokens with a case in titles and in the
masked count (see *0.4.1*). Version 0.4.2, dated 2026-11-19, reads them in the search in
attachments too and requires polanon 0.4.1 (see *0.4.2*). Version 0.4.3, dated 2026-11-22,
requires polanon 0.4.3 and leaves to it the last check before sending, a document's masking for
the knowledge base in one call and the sweep of a declined answer (see *0.4.3*). Version 0.5.0,
dated 2026-12-07, requires polanon 0.4.6, builds the masking guards once per process, offers
polanon's arbiter as `ARBITER`, off by default, and runs the image on Python 3.14 (see *0.5.0*).
Version 0.5.1, dated 2026-12-14, is the one to run with polanon 0.5.0, which its image is built
with: it erases a surname written alone as 0.5.0 masks it, names the six types 0.5.0 adds and
passes its tests with `httpx2` (see *0.5.1*). Version 0.5.2, dated 2026-12-31, requires polanon
0.7.1, reaches file names, titles and text stored as typed with a data subject request, and ends a
name where its word ends (see *0.5.2*). What is left is under *Known detection gaps* and under
*After MVP*.

Read `CLAUDE.md` (rules) and `docs/ARCHITECTURE.md` (data flow) first. Run `/env-check` at the start
of a session and `/quality-gate` before every commit, and `/pii-safety-review` as well for anything
touching the outbound path. Use `/add-page` for the repetitive parts of the hub and `/add-guard` for
a new detector, which is made in polanon.

**Definition of done for every change:** `pytest --cov` green with coverage at or above the floor in
`pyproject.toml`, `ruff check .`, `ruff format --check .` and `mypy polgate` clean, new UI strings in
both i18n files, a Conventional Commit.

## Environment
Set up once on Debian or Ubuntu. The first command installs system packages with sudo, which an
agent working here leaves to a person (`CLAUDE.md`, rule 6):

```bash
sudo apt install -y python3.12-venv python3-pip
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m spacy download pl_core_news_md
cp .env.example .env   # then set LLM_API_KEY
```

Optional: Ollama for the real stage-2 judge (`JUDGE_BACKEND=ollama`), tesseract for OCR.

---

## Done

> The guards, the pipeline, stream restore, the output sweep, the judges and the benchmark moved to
> [polanon](https://github.com/boromat/polanon) with the library, together with their tests. Test
> files marked "polanon" below are in that repository; the others are in this one.

### Step 1: skeleton — done
FastAPI app factory, Jinja2 + vendored HTMX (`polgate/static/htmx.min.js`), SQLite via
SQLModel, `/health`, PL/EN language switch, admin seeded on first start, hourly vault purge task.

### Step 2: auth and accounts — done
Signed-cookie sessions (`polgate/auth/session.py`), argon2id passwords, `current_user` redirecting to
`/login`, `require_admin` returning 403, `login` audit event. Tests: `tests/test_web_auth.py`.

### Step 3: stage-1 guards and the pipeline — done
`RegexGuard` (PESEL, NIP, REGON, KRS, ID card, passport, IBAN, card, email, phone, postcode, IP, MAC,
address, plate, VIN, all with checksums where one exists), `SecretsGuard`, `CompanyGuard`,
`DenylistGuard`, `NerGuard`, and `anonymize()` with stable, reading-order token numbering.
Tests (polanon): `tests/test_pipeline.py`, `test_recognizers_pl.py`, `test_company_guard.py`,
`test_ner_guard.py`.

> Note: `NerGuard` uses spaCy directly instead of Presidio. Presidio's `SpacyRecognizer` maps the
> OntoNotes labels, while the Polish models emit the NKJP set (`persName`, `placeName`, `orgName`), so
> Presidio silently returned nothing. Dropping it also removed a heavy dependency we were bypassing.

### Step 4: vault, stream restore, output sweep, audit — done
Fernet-encrypted vault with TTL and purge, `StreamRestorer` that never splits a token across chunks,
`sweep()` for invented tokens and hallucinated data, audit log that refuses to store personal data.
Tests: `tests/test_vault_and_audit.py`; polanon: `test_stream_restore.py`, `test_output_sweep.py`.

### Step 5: stage-2 judges — done
Shared Polish prompt, strict JSON parsing that drops anything not quoted verbatim, `MockJudge`,
`OllamaJudge`, `RemoteJudge`, and `build_judge()`, which is the hub's, in
`polgate/judge_factory.py`. Tests: `tests/test_judge_factory.py`; polanon: `tests/test_judges.py`.

### Step 6: cloud client and turn router — done
OpenAI-compatible streaming client, `assert_no_raw_values` called before every send, `run_turn()`
orchestrating anonymize → verify → stream → restore → sweep → persist → audit.
Tests: `tests/test_router.py`, including the no-leak assertion and a token split across chunks.

### Step 7: chat UI — done
Conversation list, message history, SSE streaming, per-message "what the model saw" preview, optional
approve-before-send flow, per-message extra terms to mask. In 0.4.0: a chat page with no top bar and the account at the sidebar's foot, a drawer on a
phone, Markdown answers, copying an answer, deleting and pinning a conversation, and a list that
leaves out empty conversations. The README's demo and audit picture were retaken in this look on
2026-11-17 against a stand-in provider with made-up data; the recording scripts are kept outside
the repository, in the ignored `data/demo/`.

### Step 8: files — done
PDF, DOCX, XLSX, CSV, JSON, TXT extraction with a cp1250 fallback, optional OCR, review-and-approve flow,
approved files attached to later turns. Tests: `tests/test_files.py`.

### Step 9: admin panel — done
Users, policy form (review mode, judge, retention, entity types, denylist), audit browser with filter and
paging, statistics. Tests: `tests/test_web_flows.py`.

---

### Step 10: packaging and docs — done
`docs/THREAT_MODEL.md` (what is and is not protected), `docs/GDPR_NOTES.md` (data minimisation and
pseudonymisation, not legal advice), `benchmarks/samples/` with `demo.py` for reading the masked text
and an assertion that restoration is lossless (both now in polanon), `CHANGELOG.md`, and a README
carrying the measured numbers, the configuration reference and the honest limitations.

### Step 11: security and retention — done
`polgate/security.py` (Content-Security-Policy with no `unsafe-inline`/`unsafe-eval`, hardening headers,
origin check on state-changing requests), `safe_next` against the open redirect in `?next=`,
`polgate/auth/throttle.py` (account lockout counted from the audit trail), `/account` for changing one's
own password and language, an admin password reset, and `polgate/retention.py`, which finally enforces
`Policy.history_ttl_days`. Every inline script, handler and style attribute moved into
`polgate/static/app.js` and `style.css`. Tests: `tests/test_security.py`, `test_account.py`,
`test_retention.py`.

### Step 12: measured detection — done
Two more samples (an IT ticket and an employment contract), `benchmarks/gold/*.json` with 82 annotated
occurrences, `benchmarks/run.py` scoring coverage, partial masking, wrong types and over-masking, and
`tests/test_benchmark.py` holding the numbers as floors. At the time, guards alone covered 68%, guards
plus `pl_core_news_md` covered 81 of 82 with nothing partial and nothing over-masked. The benchmark
moved to polanon and has grown since; the current numbers are in its
[benchmark notes](https://github.com/boromat/polanon/blob/main/benchmarks/README.md).

---

## Release and what is left

- [x] End-to-end run against a real provider (OpenRouter, `anthropic/claude-sonnet-4.5`). The request was
      captured at the HTTP transport as it left: for the synthetic Polish CV no mapping value was
      present, and the answer came back with the originals restored. Sample invoices from abroad,
      which are not part of the repository, showed three pipeline bugs, all fixed, and detection
      gaps: see "International formats" below.
- [x] Make the Docker image start. It could not have: the wheel carried no templates, static files or
      translations; the database defaulted to a path beside the installed package that the service
      account cannot write; and with no environment the session key was a value published in this
      repository. All three are fixed, and the `docker` job in CI builds the image and starts it with
      nothing configured.
- [x] Release pipeline. A `v*` tag runs `.github/workflows/release.yml`: the image goes to
      `ghcr.io/boromat/polgate` for amd64 and arm64, and the GitHub release takes its notes from the
      matching `CHANGELOG.md` section. polanon is released from its own repository.
- [x] Name. `polgate` for the repository, the package and the image, beside `polanon`. PyPI refused
      `piianon` as too similar to `pii-anon`, so the library is published as `polanon`, and the hub's
      working name `piigate` was blocked the same way by `pii-gate`. The hub is distributed as source
      and a Docker image.
- [x] Repositories, in this order:
      1. [x] The GitHub owner is `boromat` and the licence holder `BoroMat`.
      2. [x] The library goes first, as its own repository:
         [`boromat/polanon`](https://github.com/boromat/polanon), with its tests, the benchmark and
         the examples, published on PyPI as `polanon`.
      3. [x] The hub depends on the published `polanon` instead of its own copy; `piianon/`,
         `packaging/`, `benchmarks/`, `examples/` and the library's tests left this repository.
      4. [x] Create `boromat/polgate`, private until CI is green, and push one commit of its tree.
- [x] Screenshots and a demo for the README: `docs/images/demo.webp` (English UI),
      `docs/images/demo-pl.webp` (Polish UI) and `docs/images/audit.png`.
- [x] First release, 2026-11-03. The `0.1.0` heading in `CHANGELOG.md` was dated and CI went green
      on `main`; then the repository was made public, private vulnerability reporting (which
      `SECURITY.md` and the issue templates point to, and which GitHub offers only on a public
      repository) was switched on, and the tag `v0.1.0` was pushed. The release workflow published
      `ghcr.io/boromat/polgate` as `0.1.0`, `0.1` and `latest` for amd64 and arm64, which pulls
      without signing in, and the GitHub release with the changelog section as its notes. The
      description and topics are set.
- A later release: raise `polgate.__version__` and date its `CHANGELOG.md` heading in one commit,
      wait for CI on `main`, then push the tag `vX.Y.Z`. The workflow refuses a tag that differs from
      the package version or a heading still marked `Unreleased`.

### 0.2.0 (2026-11-13)
- [x] `start.bat` for Windows. A double click runs the hub; the first run creates `.venv`, installs
      the hub and the spaCy model and writes `.env` with generated keys. Tested from a clean copy:
      a first run, then a second one that starts in seconds.
- [x] polanon 0.2.1, then 0.2.2, as the lower bound. 0.2.2 adds the `LINK` type, which the admin
      panel lists and an existing policy switches on by itself, and masks a surname or a profile
      handle on its own once the full name or link was masked. That put three-letter surnames such
      as "Lis" into the mapping on their own, and the pre-send check found them inside "Lista" and
      refused the message; a one-word value under four letters now counts only as a word of its own
      or with a Polish case ending.
- [x] A test of the policy upgrade derives the newly enabled types from polanon instead of listing
      them, so a polanon release that adds a type does not fail this repository's CI.
- [x] A leak evaluation in `evals/`: 27 made-up conversations played through the running hub
      against a local provider that records every request. With polanon 0.2.2 and the mock judge,
      4 of 125 listed values reach the provider, 2 of 76 phrases are masked when they should not be,
      nothing is refused and every answer is restored exactly. CI runs it with `--check`, which
      accepts the misses in `evals/known_gaps.json` and fails on a new one; take a miss off that
      list when a polanon release fixes it. Ollama has not been measured yet.
- [x] polanon 0.3.3 as the lower bound. It fixed the four leaks and the two words masked by
      mistake, so `evals/known_gaps.json` is empty: nothing on the lists reaches the provider.
- [x] An existing policy gets the well-known names a polanon release adds, such as "ZUS" in
      0.3.3: `Policy.well_known_names_known` records what was offered, the way
      `entity_types_known` does for types, and a name the administrator deleted stays deleted. A
      policy saved before the column existed is taken to have been offered polanon's list as it was
      from 0.2.0 to 0.3.2 (`NAMES_BEFORE_TRACKING`).
- [x] A review of the whole project before the release, by area, every finding checked against the
      code. Fixed, each with a test: a UTF-16 text file read as cp1250 and sent unmasked; an empty
      generated key file accepted as a key; a 5 KB XLSX keeping a worker busy for minutes; the
      retention pass failing on a conversation with a message waiting to stream; the review step
      ending in a server error when the judge is down; a provider error lost because its audit row
      quoted a masked number; and retention periods that a typo switched off, a large number broke,
      or a shorter value did not apply to stored mappings.
- [x] `polgate.__version__` 0.2.0 and the dated `CHANGELOG.md` heading, in one commit.
- [x] The tag `v0.2.0`, pushed on 2026-11-13 once CI on `main` was green: the release workflow
      published `ghcr.io/boromat/polgate` as `0.2.0`, `0.2` and `latest` and the GitHub release.

### 0.3.0 (2026-11-17)
- [x] polanon 0.3.9 as the lower bound: driving licence numbers as `DRIVING_LICENCE`, 630 more
      first names, "ani nowak" in lowercase; the leak evaluation still finds 0 of 125.
- [x] The last check before sending leaves out the system prompt, which made a conversation stuck
      once the employee asked to mask a word it holds.
- [x] Names come back in the case the answer needs: polanon's `token_instructions` in the system
      prompt, `<OSOBA_1:wołacz>` restored declined, and `polgate/tokens.py` so the fingerprints,
      the check and the preview read cased tokens.
- [x] The company knowledge base, stage B: see *Company knowledge base* below.
- [x] Data subject requests: find, export and erase one person, under Admin, Data subjects.

### 0.4.1 (2026-11-18)
- [x] polanon 0.4.0 as the lower bound. It masks a person named again in another case as
      `<OSOBA_1:dopełniacz>`, which `TOKEN_PATTERN` does not match, so a conversation title that
      opened with one lost its `<` and showed the rest as text. The title code in
      `polgate/llm/router.py` reads tokens with `CASED_TOKEN_PATTERN`.
- [x] The masked count under a message just sent comes from the server with the `preview` event
      (`TurnEvent.count`, the message's `entity_count`) instead of `app.js` counting tokens with a
      pattern of its own, which missed cased tokens and said 1 where a reload said 2.

### 0.4.2 (2026-11-19)
- [x] The search in attachments reads tokens with `CASED_TOKEN_PATTERN`
      (`polgate/retrieval/select.py`): a token with a case counts as the token it declines when
      passages are ranked, and a long row is never cut inside one. `polgate/knowledge/search.py`
      keeps `TOKEN_PATTERN` on purpose, since the stable tokens of the index never carry a case.
- [x] polanon 0.4.1 as the lower bound: a PESEL in any grouping after its label, names in Cyrillic
      lookalike letters, a KRS number as KRS; the leak evaluation still finds 0 of 125.

### 0.4.3 (2026-11-22)
- [x] polanon 0.4.3 as the lower bound, and three of the hub's own workarounds removed:
      - `assert_no_raw_values` (`polgate/llm/openai_compat.py`) asks `polanon.leaked_tokens`
        instead of searching each value itself with the masking's thresholds copied in
        (`_SHORT_NUMBER_LENGTHS`, `_short_word`, `_without_tokens`). 0.4.2's `leaked_tokens`
        missed two kinds of token-shaped text the hub's own check had read (see *Known detection
        gaps*); 0.4.3 reads both, so the hub needs nothing of its own around the call.
      - `polgate/knowledge/index.py` calls `index_chunks` once.
      - `polgate/llm/router.py` sweeps the answer as restored; `_for_sweep` is gone.

### 0.5.0 (2026-12-07)
- [x] polanon 0.4.6 as the lower bound: a name right after an escape written out (`\r\n`, `\t`,
      `\u015b`) is masked, which 0.4.3 sent whole from a pasted log or JSON; the guards find a
      name typed after a token's colon, `<OSOBA_4:Kubiak>` masked as `<OSOBA_4:<OSOBA_5>>`; one
      or two letters left where two known values cross are no value, so the last check no longer
      refuses for them. The hub does not use `plain_input`, so the colon fix reaches its chat.
      The arbiter of 0.4.5 is a setting of its own, below. The leak evaluation still finds 0 of 125.
- [x] The leak evaluation has three conversations more (`evals/conversations.json`): a ticket and
      a CRM export pasted with their escapes written out, a template with a surname typed after a
      token's colon, logins written as first.last. 0 of 131 values leak on 0.4.6, 65 of 65 answers
      come back exactly; the hub at 0.4.3 on polanon 0.4.3 sends 3 of the new values, so the
      evaluation now guards the floor too.
- [x] A title draws `<OSOBA_1:<OSOBA_2>>`, a name typed after a token's colon and masked, as one
      bar: `polgate.tokens.DRAWN_TOKEN_RE` is what the title code in `polgate/llm/router.py` and
      `redacted`/`redacted_plain` in `polgate/rendering.py` read. It is for drawing only; the
      check, the fingerprints and the preview keep `WRITTEN_TOKEN_RE`, polanon's restore pattern.
- [x] The image runs Python 3.14, and CI tests 3.12, 3.14 and 3.15. Dependabot's move to 3.15 was
      declined: every dependency of the hub has wheels for 3.15 on amd64 and arm64, but
      onnxruntime 1.32, which the arbiter needs, stops at 3.14. Move the image on once it has them.
- [x] The guards are built once per process (`polgate/masking.py`), for the policy's denylist and
      `SPACY_MODEL`, and again when either changes (`lru_cache(maxsize=1)`). `build_anonymizer`
      built them for every request, and polanon keeps the loaded spaCy model inside its guard, so
      every masking loaded it again, about 0.6 s. Each shared guard is wrapped in `OneAtATime`,
      which runs `detect` and any other method polanon calls, such as the NER guard's `_review`,
      under one `RLock`: the model is not shared safely between threads, and polanon masks in a
      thread, so the hub masks one text at a time, as polanon's gateway does with one worker.
      A deployment with several uvicorn workers gets a set of guards per process.
- [x] polanon's arbiter as `ARBITER` and `FASTPDN_DIR` (`polgate/config.py`), off by default.
      `masking.arbiter_problem` says why one asked for cannot run (`model`: `SPACY_MODEL` is not
      `pl_core_news_md`; `missing`: `polanon[arbiter]` or the export), and the hub then masks with
      the spaCy guard alone: the dashboard warns, `run.sh` and `start.bat` print a note, the log
      says so once. `masking.arbiter_masks` is the one rule for "it masks": the dashboard's
      summary and the ` arbiter` flag in each `message_sent` audit row both read it. The image installs `.[ocr,arbiter]`, about 90 MB, and sets
      `FASTPDN_DIR=/models/fastpdn` for a read-only mount; the export is not in the image (about
      500 MB, CC-BY-4.0, made with torch). On the leak evaluation it changes no number and takes
      about 1.3 times as long; its gain is on prose the spaCy model misses (polanon's numbers).

### 0.5.1 (2026-12-14): polanon 0.5.0
The hub installs the newest polanon by itself, so this had to be released as polanon 0.5.0
reached PyPI; the image of 0.5.1 is built with it. Tested against polanon 0.4.6 and 0.4.8,
against 0.5.0 from its `main` and its release branch with `PYTHONPATH` set to a checkout of each,
and before the tag against 0.5.0 from PyPI, in a fresh venv.
- [x] A surname written alone is its person's key, `<OSOBA_1:nazwisko:celownik>` for "Kowalskiemu"
      after "Jan Kowalski", where 0.4.x gave it `<OSOBA_2>`. The hub stored the key as `UNKNOWN`
      (polanon's `entity_type_for_token` reads it only from 0.5.0), and `subjects._matches` tied a
      lone surname to its person through `PERSON` rows alone, so erasing Jan Kowalski left the row,
      the surname in the message as typed and in the stored answer. `polgate.tokens.entity_type_of`
      now types the key in the router and the upload, `subjects._type_of` reads a row stored as
      `UNKNOWN` from its key, and `_matches` takes every key whose token before the colon is the
      person's (`polgate.tokens.base_of`); the lone-surname guess no longer takes a key polanon
      wrote with another person's token. The export looks up the key as written before the token
      it declines, so the surname is not written as the whole name.
- [x] A surname another person of the conversation bears too (`subjects._shared`) is no spelling
      looked for everywhere: with "Piotr Kowalski" in the conversation, "Kowalski" would have
      found Piotr Kowalski's messages, exported them as typed and erased the surname in them. It
      is erased in the texts that hold the person's token for it (`subjects._forms_in`).
- [x] Every case a name was written or restored in is erased: `_forms_in` restores each of the
      person's tokens in a text with `polanon.stream_restore.restored`, as the answer was restored,
      so "Jana Kowalskiego" (`<OSOBA_1:dopełniacz>`, no key of the mapping) in a message and
      "Janowi Kowalskiemu" or a surname the model wrote in an answer go too. Before, a message
      that named the person in two cases kept the second, on every polanon since 0.4.0.
- [x] `knowledge.search._next_token` counts a surname's key with its person's number, so a person
      the knowledge base brings never takes `<OSOBA_1>` while `<OSOBA_1:nazwisko:...>` still holds
      it after the person's own row expired.
- [x] The six types 0.5.0 adds are named in both languages and grouped on the policy page: a new
      group, Cases and property, for `CASE_NUMBER`, `CASE_REFERENCE`, `LAND_REGISTER` and
      `PARCEL`; `COORDINATES` with people and places, `KSEF` with money.
- [x] The leak evaluation: "I C 1234/24" came off `must_survive`, since 0.5.0 masks it; 0 of 131
      values leak on 0.4.6 and on 0.5.0.
- [x] Two tests pass with `httpx2` as well, which Starlette's test client takes once spaCy's
      `weasel` 1.1.0 installs it; CI had failed on them since 9 December, `main` included (see
      *Pitfalls*).
- [x] The release: `polgate.__version__` 0.5.1 and the dated `CHANGELOG.md` heading in one
      commit, the tag `v0.5.1` once CI on `main` passed.
- [x] Once the hub requires polanon 0.5.0: put "I C 1234/24" on `must_not_leak` of `court-case`
      and drop `SURNAME_TOKENS` and its skip in `tests/test_subjects.py` (done with 0.7.0, below).
- [ ] Consider polanon's `entity_type_for_token`, which reads a surname's key from 0.5.0, in place
      of `polgate.tokens.entity_type_of`.
- Left as they are, both erring on the safe side: a queued message, which has no masked text yet,
  keeps a surname another person bears too; and a text holding a surname's token is checked
  against its person's row, so once that row expires before the surname's own, the token is
  replaced with the expired marker on replay although the surname's row could still restore it.

### 0.5.2 (2026-12-31): polanon 0.7.1
Tested against polanon 0.7.0 as the changes were made and against 0.7.1 from PyPI for the release.
- [x] polanon 0.7.0 as the lower bound. A person first named in another case is kept in the
      nominative: "Piotrem Wiśniewskim" goes out as `<OSOBA_1:narzędnik>` and the vault holds "Piotr
      Wiśniewski". Every reader of masked text took such a token already (`WRITTEN_TOKEN_RE`); three
      places relied on the vault holding the name as typed.
- [x] `subjects._learn_written_cases` reads the cases a name was written in from the masked texts,
      so a queued message and a text whose mapping expired are found by them again (since replaced,
      see `_every_case` below).
- [x] The export restores each token in its case (`polanon.stream_restore.restored`), not as the
      mapping holds it.
- [x] `knowledge.search._conversation_token` prefers the token the message went out with. The
      message's own spelling is no value of the mapping any more, so `prepare` gave it a second
      token, and the passage named the person by that one.
- [x] The four types 0.6.0 adds are named and grouped, and `OFF_BY_DEFAULT` follows polanon's
      `DEFAULT_ENABLED`, which leaves `BUSINESS_DOCUMENT` off; the leak evaluation failed on three
      numbers of invoices and orders the hub had masked.
- [x] A policy that names only types polanon does not know is read as masking off, which the pages
      say; polanon raises for it since 0.6.0 (`policy_loader.enabled_entities`).
- [x] Erasing a person takes the name out of the encrypted title of a knowledge base document and
      of an attachment's file name: `subjects._erased_name` sets the original beside the masked name
      and erases what stood under the person's tokens. Where that is not certain, as between two
      tokens side by side, the masked name replaces the original.
- [x] `subjects._every_case` looks for the whole name in all seven cases, which replaced reading
      the cases from the masked texts, and `_erased_masked` erases a name masking let through from
      the columns stored in plaintext, the conversation's title among them.
- [x] `subjects._spelling` matches a value as words of their own: "Jan Nowak" was found in "Jan
      Nowakowski" and erased there. "_" and a hyphen end a word, as file names join them, but not a
      hyphen before a capitalised word after a name written with spaces, "Jan Nowak-Kowalski".
- [x] polanon 0.7.1 as the lower bound. `mask_known_values` finds a person's whole name in every
      case, so a message sent while masking was off is replayed masked, "Piotrem Wiśniewskim" as
      `<OSOBA_1:narzędnik>`; before, "Piotrem" stayed readable beside the surname's token.
- [x] The release commit: `polgate.__version__` 0.5.2 and the dated `CHANGELOG.md` heading.
- [ ] The tag `v0.5.2`, once the commit is on `main` and CI passed there.
- Left readable in such a replayed text: the first name in a file name joined with "_",
  "CV_Piotrem_Wiśniewskim.pdf", and a declined one polanon cannot decline, "Johnem Smithem".
- Still matched too much: a double surname in capitals or joined, "JAN NOWAK-KOWALSKI" and
  "Jan-Nowak-Kowalski.pdf", the second half of one for a surname alone, and a namesake.
- Not matched: a name or an address run together with other text, "Jan Nowak2024" and
  "CV_jan@example.com"; "Jan Nowak-Umowa.pdf", which reads as a double surname; a name polanon
  cannot decline in another case, "John Smitha"; and a phone number after "48" without a plus.
- Not erased, on purpose or for want of a way: a name on the policy's denylist or allowlist, which
  is a setting that masks it or leaves it readable; an account's user name; a surname alone in a
  text whose mapping expired; and the vectors of a passage computed before the erasure.
- [ ] With a knowledge base that knows the person, a name first written in another case is kept in
      that case: `KnowledgeSearch.prepare` hands the spelling to the masking as a known value.

### Search in long attachments (in 0.2.0)
- [x] Search in long attachments, stage A: the files of one conversation. A file over the
      attachment budget is indexed on the first turn that needs it, in passages of
      `RETRIEVAL_CHUNK_CHARS`, embedded in batches of `EMBEDDING_BATCH_SIZE` through an
      OpenAI-compatible `/embeddings` endpoint, and stored in `AttachmentChunk`, unique per file,
      position and model. Each turn ranks the passages for this message and the previous one, by
      cosine and words in common with tokens matched exactly, and sends the best `retrieval_top_k`
      that fit the budget. The page says when it indexes and when a file is longer than
      `RETRIEVAL_MAX_CHUNKS_PER_FILE` passages. No new data flow until `EMBEDDING_MODEL` is set.
      - The passages are masked with the turn's mapping and checked by `assert_no_raw_values` before
        they are embedded, and so is the question. The conversation's vault mapping is what makes
        the tokens of a file and of a question meet, so polanon's stable pseudonyms are not needed
        here; they are for stage B, where documents and conversations do not share a mapping.
      - A passage with a token the mapping no longer has is skipped and counted (`stale_passages`
        on `message_sent`); an endpoint that fails or a refused text falls back to the file cut as
        before, audited as `attachment_search_failed` with the reason and the number of files.
      - Vectors are stored in plaintext, with the reasoning and its caveat in `docs/THREAT_MODEL.md`.
      - The admin policy page has the switch and the passages per file; retention and rejection
        delete the passages; the retention report counts them apart.
      - `evals/run.py` sends its attachments through the search and checks what reaches
        `/embeddings`: 0 of 125 values leak. `evals/retrieval.py` scores the ranking: 16 of 16
        answers past the budget reach the model with the search, 0 with the file cut, on stand-in
        vectors, and 16 of 16 with bge-m3 in LM Studio, which alone puts the answer first for all
        16 questions; `evals/README.md` has both runs and the steps.
- [x] Measure the search with a real embedding model: bge-m3 in LM Studio, on 13 November 2026,
      16 of 16 answers past the budget reach the model, and vectors alone put every one first.

### Company knowledge base on polanon.index (stage B, in 0.3.0)
Documents the whole company may ask about, such as regulations and procedures, uploaded once by an
administrator under Admin, Knowledge base (`polgate/web/knowledge.py`), and searched by every
signed-in employee's turns, as the owner decided on 17 November 2026. Code in `polgate/knowledge/`,
tests in `tests/test_knowledge.py` and `tests/test_web_knowledge.py`.
- [x] **Masking.** `index.ingest` cuts the extracted text with `split_passages` and masks the file
  name and the passages with `polanon.index.index_chunks`, through the hub's own anonymizer without
  its judge and with `Pseudonyms` under a key derived from the vault key
  (`vault.pseudonym_key`). What each token stands for goes into `KnowledgeToken` through
  `KnowledgeMappingStore`, encrypted, never into the passages; the file and its text are not kept.
  A document is refused when masking fails, when an original value is still found in its passages,
  when it has no text, when it has more than `RETRIEVAL_MAX_CHUNKS_PER_FILE` passages, and while the
  policy masks nothing.
- [x] **Review and publish.** A document waits, masked, for the administrator to read it; publishing
  embeds its passages for `EMBEDDING_MODEL`, checked against the store first, and a new model gets
  vectors of its own from the stored passages ("Index again" on the page).
- [x] **Withdrawal.** `store.withdraw` deletes the document, its passages and the tokens no other
  document uses (`KnowledgeTokenUse`).
- [x] **Questions.** `KnowledgeSearch.prepare` masks the message with `mask_query` before the turn
  masks it; a name the store holds that the conversation has no token for, a surname alone among
  them, gets the conversation's next number and goes to the turn's masking as a known value, so
  the message, the judge and the last check see it masked. `KnowledgeSearch.search` embeds the
  question, ranks with `polgate/retrieval/select.py` and writes every stable token of the chosen
  passages as the conversation's: the provider never sees a stable token, and the vault keeps the
  new ones. The policy page switches the knowledge base off; it shares `retrieval_top_k` with the
  attachments and has `KNOWLEDGE_BUDGET_CHARS` of its own.
- [x] **Memory.** Every published passage of the configured model is read and ranked per turn, in
  memory: a few thousand passages of 1 024 numbers are a few megabytes, and a company's
  regulations rarely hold more.

Still open, each worth an issue:
- The leak evaluation does not cover the knowledge base yet: `evals/run.py` plays attachments, and a
  set of published documents with questions about them would measure what reaches the chat and
  the embeddings endpoint from it.
- A surname alone in a question and the full name in a passage are two tokens: "Kowalczyk" asked
  about and "Jan Kowalczyk" in a regulation reach the model as `<OSOBA_1>` and `<OSOBA_2>`.
  polanon stores the surname under a token of its own; joining the two would need to know that
  only one person of that surname is meant, so the hub leaves them apart rather than merge two
  people.
- A document masked before a polanon release that detects more is not masked again: the
  extracted text is not kept, so it has to be uploaded again.
- Found by a review before the first commit, fixed with a test each: every spelling of a name
  the base knows gets its own conversation token, "Wróblowi" after "Wróbel" went out in clear; a
  document over about 50 000 characters ran past SQLite's limit on query variables; an upload and
  a withdrawal at once could delete a token a passage still used, so both take
  `store.WRITE_LOCK`, a token and its use are written in one transaction and a document is
  `indexing` until its masking ends; a title with a token the store lost was sent with it.
- polanon's collision record lives in memory (`knowledge.index._COLLISIONS`); after a restart the
  store reports a collision again, which costs one more masking pass, never a wrong token.
- Visibility per group: every signed-in employee draws on every published document. A group would
  be a table of its own and a column on `KnowledgeDocument`, both additive.

### Found in the review before 0.2.0, all fixed
Most severe first; each was confirmed by reading the code, the first by running it.
- [x] **A token's number was given to somebody else once its vault row expired.** The allocator
  counts from the live mapping, so after `vault_ttl_days` the next person named became `<OSOBA_1>`
  again, while earlier messages, an attached file or an indexed passage still said `<OSOBA_1>` for
  the old one, and the answer came back with the new person's name. Fixed: messages and files record
  a keyed fingerprint of each token's value (`token_fingerprints`, `polgate/vault/fingerprints.py`);
  a replayed token whose value is gone or changed becomes "[dane wygasłe / expired data]", and a
  passage holding one is skipped. Rows from before carry no fingerprints and are checked only for a
  token that has no value at all.
- [x] **Two turns at once in one conversation could give one token to two people.** Both loaded
  the mapping before either stored it. Fixed with a lock per conversation
  (`vault.conversation_lock`) held by a turn and by an upload from reading the mapping to storing
  it. It is in memory, which covers the hub's single process; running more workers would need the
  database to arbitrate, with a unique key on (conversation, token) and a retry.
- [x] **Closing the tab while the answer streamed left no `message_sent` row,** though the provider
  had the message. The turn now records it, marked `interrupted`, on the way out.
- [x] **The answer stream** stopped without an error event on a chunk whose `delta` is `null`, and
  read an error the provider sends inside the stream as the end of a normal answer. Chunks of
  another shape are skipped now, and an error inside the stream ends the turn as a provider error.
- [x] Smaller, each with a test: OCR checks for its Polish and English data and refuses a picture
  over 50 million pixels; a CSV with a quote left open is read; a `"` or `&` in `ADMIN_PASSWORD` no
  longer stops `start.bat`; the policy summary counts no type when none is on; `GET /chat` creates
  nothing, and signing in makes the first conversation; the retention pass runs in a thread;
  `polgate/schema.py` backfills an enum column by name and drops an indexed leftover column.

### Known detection gaps worth an issue each
They are polanon's and belong in
[its issue tracker](https://github.com/boromat/polanon/issues). Each was
checked again against polanon 0.3.9. 0.3.3 fixed the PESEL with a typo after its label, the street
without "ul." or a postcode, the password after "Hasło administratora:", the feminine surname in
another case and the over-masking of "ZUS" and "Płatnik"; 0.3.6 fixed "ani nowak", a first name
that is also a word typed in lowercase before a common surname.
- [x] The login part of an e-mail address, `first.last`. Up to polanon 0.3.9 "jan.nowak" came out
      as "<OSOBA_1>.nowak" without the language model, and "anna.kowalczyk" as "<OSOBA_1>.kowalczyk"
      with it too, the surname next to the token where the last check could not see it. Checked again
      on 2026-12-07: polanon 0.4.3 and 0.4.6 mask "jan.nowak", "anna.kowalczyk" after its address and
      "tomasz.wrobel" whole, as one person, with the spaCy model and without; the leak evaluation's
      `account-logins` conversation keeps it that way.
- [x] `index_chunks` masked the other forms of a surname written alone, "Wróbla" and "Wróblowi"
  after "Jan Wróbel", only on a later call, so the hub called it twice. polanon 0.4.2 does it in
  one call, and the hub calls it once.
- [x] polanon 0.4.2 read token-shaped text as a token and never looked inside it. Two kinds carry
  a value: a word after a token's colon that names no case, a surname typed in place of one
  (`<OSOBA_1:Kowalski>` went out as typed once "Kowalski" was in the mapping), and a placeholder
  that stands for itself whose name is a value the mapping hides (`<ADMIN_2024>` where
  `ADMIN_2024` is a password: the masking masked it, but `leaked_tokens` left the entries that
  stand for themselves out, so the last check missed it). polanon 0.4.3 masks the first as
  `<OSOBA_1:<OSOBA_2>>` and its `leaked_tokens` reports both, so the hub requires it.
- [x] The hub's own gap, fixed: a word an employee asked to mask that also occurs in
  `SYSTEM_PROMPT` ("company") made the final check refuse every turn of that conversation. The
  check now reads what came from people and files and leaves out the system prompt, which is the
  hub's constant and holds nobody's data.

### After MVP (separate iterations)
- In polanon: a GLiNER-PL guard (optional extra) as a second engine, scored with its benchmark.
- Grow polanon's annotated corpus. Documents written by the author of the guards are a regression
  check, not evidence; documents from someone else would be worth more than any other single addition.
- [x] **International formats.** The owner chose to cover them. `InternationalGuard` finds foreign
  VAT and company numbers, bank accounts, phones, addresses, postcodes, legal forms and labelled
  names; a known value inside a longer word no longer makes the final check refuse a document; and
  three synthetic foreign invoices joined the benchmark. On the sample invoices from abroad nothing
  is refused and only city names still leave. Still open, in polanon: a second NER model for English
  prose, which would need the owner's approval to download (`en_core_web_sm`, about 13 MB) and a
  language switch in `NerGuard`.
- In polanon: surrogate mode (Faker `pl_PL`, declension-aware restore) behind a flag.
- [x] Per-subject export and deletion, for data-subject requests: `polgate/subjects.py` and
  Admin, Data subjects (`polgate/web/subjects.py`), tests in `tests/test_subjects.py`. Found by the
  stable token of the value, so every case of a name; a surname polanon 0.5.0 wrote with the
  person's token is theirs, and a lone surname with a token of its own goes with the person only
  while nobody else in the conversation or the knowledge base bears it (see *0.5.1*
  above). Not found: a surname alone, or a name polanon cannot decline in another case, in
  a text whose mapping expired. Every message and file is decrypted for each request, which is fine for a company's
  hub and slow for a very large one.
- Alembic, once the schema starts changing in ways `polgate/schema.py` cannot express. That module
  adds columns and refuses everything else on purpose; a rename, a retype or a data migration still
  needs a real tool. Additive changes need nothing.
- [x] Split the library into its own distribution and repository: it is
  [polanon](https://github.com/boromat/polanon), released from there to PyPI, and this repository no
  longer carries a copy.
- MCP server and Open WebUI filter wrappers around `polanon.Anonymizer`.

## Pitfalls collected during research and implementation
- LiteLLM's Presidio guardrail has open bugs restoring tokens in responses (#22821, #6247). Restore
  yourself, deterministically, as `StreamRestorer` does.
- Presidio's Polish support is thin and its NER mapping does not fit the Polish spaCy models; that is why
  polanon has its own `recognizers_pl.py` and `ner.py`.
- Models inflect tokens in Polish (`<OSOBA_1>a`) unless told how not to. The system prompt now asks
  for the case after a colon, `<OSOBA_1:wołacz>`, which polanon restores declined. Anything that
  reads a stored text for its tokens uses `polgate.tokens.WRITTEN_TOKEN_RE`, the pattern polanon's
  restore reads, not `TOKEN_PATTERN`: a stored answer holds cased tokens, and the fingerprints
  missed them until they did.
- Allocate tokens in reading order, then substitute right-to-left. Doing both backwards numbers the first
  person in a text `<OSOBA_2>`, which confuses readers and the model.
- Never store originals unencrypted and never put them in `AuditEvent.detail`; `audit.log` enforces this.
- Prefer adding a field to renaming one. `polgate/schema.py` can add a column to a running
  installation; it cannot rename one, and the old column left behind is `NOT NULL` with no default,
  which makes every insert into that table fail until somebody drops it.
- `\b` treats an underscore as a word character, so `\bpassword` never matches `DB_PASSWORD`. Use
  `(?<![A-Za-z0-9])` when a keyword can carry a prefix.
- Two patterns describing the same organisation from opposite ends produce overlapping spans, and
  `merge_spans` keeps only one of them. A guard that can do that has to hand over the union itself,
  as `_coalesce` in polanon's `guards/company_pl.py` does, or half the name stays in the clear.
- Starlette's test client uses `httpx2` once it is installed, and spaCy's `weasel` has installed it
  since 1.1.0 (9 December 2026); without it, the client is `httpx`. Tests that touch the client's
  cookies must work with both: edit a cookie in place (`cookies.set(name, value, domain=...,
  path=...)` with the domain and path of the one the hub set), since a second cookie of the same
  name is sent in an order that differs between the two, and hand cookies to an `httpx` client as
  a plain `dict`, since `httpx` cannot read `httpx2`'s jar. The hub itself uses `httpx` only.
- Nothing inline in a template. One `style="width: {{ x }}%"` is enough to force `unsafe-inline` into
  the Content-Security-Policy and undo the whole point of it; pass the number as `data-width` instead.
