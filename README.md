# polgate

[![CI](https://github.com/boromat/polgate/actions/workflows/ci.yml/badge.svg)](https://github.com/boromat/polgate/actions/workflows/ci.yml)
[![Masking engine: polanon](https://img.shields.io/pypi/v/polanon?label=engine%3A%20polanon)](https://pypi.org/project/polanon/)
[![Docker image](https://img.shields.io/badge/docker-ghcr.io%2Fboromat%2Fpolgate-blue)](https://github.com/boromat/polgate/pkgs/container/polgate)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**English** | [Polski](README.pl.md)

**A self-hosted hub that lets employees use Claude or GPT on real work material without sending
personal data to the provider.** Personal data is masked locally before the request leaves the
network and restored in the answer. Polish-first: PESEL, NIP, REGON, ID cards and IBAN are validated
by checksum, KRS numbers are read next to their label, company names are found by their legal form,
and people and places come from a Polish NER model. Invoices from abroad are covered too: foreign
VAT and company numbers, bank accounts, addresses and phones are read by the labels and formats they
are printed in. The provider gets a token in place of everything the rules and the model find; what
they miss goes out as it was typed, and [the threat model](docs/THREAT_MODEL.md) lists the known
gaps.

The masking engine is [polanon](https://github.com/boromat/polanon), a separate library that pip
installs from [PyPI](https://pypi.org/project/polanon/); this repository holds the hub around it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/demo-dark.webp">
  <img src="docs/images/demo.webp" alt="A message with a name, a PESEL, a phone number, an e-mail address, an IBAN and a company is sent; the answer streams back with the originals in place, and &quot;What the model saw&quot; shows that the provider received only tokens such as OSOBA_1 and PESEL_1.">
</picture>

<sub>Recorded against a stand-in provider on the developer's machine, with synthetic data.</sub>

## What it does

```
employee ──▶ hub (your server) ──▶ cloud model
   "Anna Wiśniewska, PESEL 45831523452, konto PL61109010140000071219812874"
        │  stage 1  deterministic guards: regex + checksums + Polish NER + your denylist
        │  stage 2  optionally, a small local model (Ollama) reviews the masked text for what
        │           still identifies someone; the default JUDGE_BACKEND=mock is a demo stub
        ▼
   "<OSOBA_1>, PESEL <PESEL_1>, konto <IBAN_1>"        ← what the provider sees
        ▼
   the answer streams back with tokens, and the hub swaps the originals in as it streams
```

## Try it

**The hub, in Docker.** Nothing to install but Docker: the image holds the hub, polanon with its
spaCy model and Tesseract for scans, on Intel and ARM machines alike.

```bash
export ADMIN_PASSWORD=$(openssl rand -hex 12)  # the administrator's first password
export LLM_API_KEY=sk-or-...                   # your provider's key, OpenRouter by default
docker run -d --name polgate -p 127.0.0.1:8000:8000 -v polgate-data:/data \
    -e ADMIN_PASSWORD -e LLM_API_KEY ghcr.io/boromat/polgate:0.5
```

Open http://127.0.0.1:8000, sign in as `admin` with that password (`echo $ADMIN_PASSWORD`) and
change it on the account page. Without `ADMIN_PASSWORD` the hub generates one on its first start:
`docker exec polgate cat /data/initial-admin-password`. Without `LLM_API_KEY` masking, uploads,
the "what the model saw" preview and the admin panel work, and answers need the key. Another
OpenAI-compatible provider is `-e LLM_BASE_URL=... -e LLM_MODEL=...`; a model on the same machine,
such as Ollama, is `-e LLM_BASE_URL=http://host.docker.internal:11434/v1`, on Linux with
`--add-host=host.docker.internal:host-gateway`. `-p 127.0.0.1:8000:8000` keeps the hub on this
machine; a team reaches it behind HTTPS, see the [company deployment](#run-from-source). The
volume `polgate-data` keeps the database, the uploads and the keys; keep a copy of `vault.key`
from it elsewhere. The image is tagged with the version, such as `0.5.0`, the minor version,
`0.5`, and `latest`.

| You want | Install |
|---|---|
| The hub, a chat for the whole company | `docker pull ghcr.io/boromat/polgate:0.5` |
| The masking in your own Python code | `pip install polanon` |
| A gateway that masks calls from tools you already use | `docker pull ghcr.io/boromat/polanon-gateway:0.3` |

**Just the masking, in your own code.** That is polanon, whose core needs nothing beyond the
standard library:

```bash
pip install polanon
polanon "Jan Kowalski, PESEL 50810112354, konto PL61109010140000071219812874"
# <OSOBA_1>, PESEL <PESEL_1>, konto <IBAN_1>
# the mapping back to the originals goes to stderr, or to a file with --mapping PATH
```

[polanon's README](https://github.com/boromat/polanon#readme) shows the Python API, streaming
restore, the optional language model and the stage-2 judge.

## How well it detects

Detection is polanon's, and so is the benchmark that measures it. On its eleven annotated sample
documents, eight Polish and three invoices from abroad, the rules alone fully mask 86% of the values
and the rules with `pl_core_news_md` mask 98%, with nothing left half-masked; Presidio, on the same
documents with the same model, fully masks 66%, 76% at its most lenient. Eleven short documents are a
regression check, not a research benchmark, and they were written by polanon's author, who tuned
its rules on them. The [benchmark notes](https://github.com/boromat/polanon/blob/main/benchmarks/README.md)
give the numbers per entity type and say what is missed and why.

The hub measures what reaches the provider in its own [leak evaluation](evals/README.md): 30
made-up conversations, 65 turns and four attached files, played through the running hub against a
stand-in provider that records every request. Its first run, on polanon 0.2.2, found 4 of the 125
values that must stay inside reaching the provider and 2 of 76 ordinary phrases masked when they
should not have been. polanon 0.3.3 fixed all six, and with it nothing on the lists reaches the
provider, nothing is masked by mistake, no turn is refused and every answer comes back exactly as
typed. Three conversations added for 0.5.0 hold what polanon 0.4.4 to 0.4.6 fixed, escapes written
out and a surname typed after a token's colon: the hub at 0.4.3 sends 3 of their values, 0.5.0 none. The hub's author wrote those conversations as well, so this is a regression check rather
than a leak rate to expect; the evaluation's notes say what each miss was. With the search in
attachments on, the passages and questions sent for embedding are checked as well, with the same
result. A second evaluation measures the search itself: of 16 questions whose answer lies past the
attachment budget, none reaches the model when the file is cut and all 16 do with the search,
measured both with stand-in vectors and with bge-m3 running locally in LM Studio, which on its
own puts the passage with the answer first for every question.

## Features

- **Chat like any assistant**, with conversations, history and streamed answers in Markdown. A
  conversation can be pinned, copied from and deleted, and the page works on a phone.
- **"What the model saw"** next to every message, so nobody has to trust the masking blindly.
- **File uploads**: PDF, DOCX, XLSX, CSV, JSON, TXT, and images and scanned PDFs when tesseract is
  installed. Files can require approval before their masked text is attached.
- **Search in long attachments**: a file longer than the attachment budget sends the passages that
  match each question, not only its beginning. It needs an embedding model, and a local one is the
  recommended choice for a company: with LM Studio or Ollama running bge-m3 on the same server, the
  masked document never leaves it. Off until `EMBEDDING_MODEL` is set.
- **Company knowledge base**: an administrator uploads the regulations and procedures everybody
  asks about once, reviews them masked and publishes them, and every employee's question gets the
  passages that answer it. Documents are masked with tokens that are the same in every document,
  their values encrypted apart, and a turn writes the passages in the conversation's own tokens, so
  a person named in the chat and in a regulation is one token to the model. A surname alone that a
  regulation names is masked in the question too. Needs `EMBEDDING_MODEL`, like the search in
  attachments.
- **Stable tokens**: the same person is `<OSOBA_1>` for as long as the vault keeps the mapping (30 days
  by default), so the model can reason about them across turns. Named first as "Piotrem
  Wiśniewskim", a person goes out as `<OSOBA_1:narzędnik>`: the same token, with the case.
- **Names come back in the right case**: the model writes the case a person stands in after the
  token, `<OSOBA_1:wołacz>`, and "Odpisz Janowi Kowalskiemu" gets an answer that opens "Szanowny
  Panie Janie Kowalski" rather than repeating the name in the form the message had. An employee
  who uses the hub in English gets the English note, which asks for tokens as written.
- **Encrypted vault** for the token mapping, and **retention that actually deletes**: mappings, message
  history and uploaded files all disappear on the schedule the admin sets.
- **Audit log** recording entity types, counts and hashes, never the values themselves.

  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/audit-dark.png">
    <img src="docs/images/audit.png" alt="The audit log: a sent message lists the kinds of data it masked, EMAIL, IBAN, ORG, PERSON, PESEL and PHONE, one of each, and no value.">
  </picture>

- **Admin policies**: approval mode per channel, stage-2 behaviour, retention, which entity types to
  mask, names to always mask, and names never to mask — Facebook, Google Ads, Canva and the other
  platforms a team talks about, matched in every Polish case form.
- **Data subject requests**: an administrator names a person by a PESEL, an e-mail address or a
  name, and the hub finds them in every conversation, file, queued message and knowledge base
  document, the name in every case it was written in. The export, a JSON file, writes out this
  person only, everybody else staying a token; erasure replaces each spelling and token with a
  marker and deletes the vault entries, the knowledge base values and the uploads that held them.
- **Any OpenAI-compatible provider**: OpenRouter, OpenAI, or a fully local Ollama model. With
  `LLM_API_KEY` left empty no `Authorization` header is sent, so an endpoint that needs no key works.

## Security

The hub holds the decrypted history and the mapping that reverses every mask, so the browser side is
treated as seriously as the outbound side.

- **No known original leaves.** `assert_no_raw_values` runs before every chat request to the provider
  (the `remote` stage-2 judge, a testing aid, sends stage-1 text without it) and raises if any
  known original appears in the payload outside the conversation's tokens. polanon's `leaked_tokens`
  searches by the rules the masking follows, so a value in capitals or with its spaces changed
  counts too, and a short number such as a PIN counts where polanon would mask it, so a date
  holding its digits does not. Enforced in code and tests, not by asking the model nicely.
- **Content-Security-Policy with no `unsafe-inline` and no `unsafe-eval`.** There is no inline script,
  no inline event handler and no `style=` attribute anywhere in the templates; behaviour lives in one
  file under `/static` behind `data-` hooks. A test fails if any of it creeps back.
- **CSRF**: `SameSite=Lax` session cookies plus an origin check that refuses cross-site state-changing
  requests.
- **Sign-in**: argon2id, an account lockout after repeated failures counted from the audit trail and
  holding against parallel guesses, sessions that end everywhere when the password changes, a
  10-character minimum, and `?next=` restricted to paths inside the hub.
- **At rest**: Fernet for the vault, message history and extracted file text; uploads stored `0600`.

`docs/THREAT_MODEL.md` is the honest version, including what none of this protects against.

## The engine and the hub

| Part | Where it lives | Purpose |
|---|---|---|
| [polanon](https://github.com/boromat/polanon) | its own repository, installed from [PyPI](https://pypi.org/project/polanon/) | the anonymization library: guards, judge, stable tokens, stream restore, output sweep |
| `polgate/` | this repository | the hub: FastAPI and HTMX interface, accounts, vault, files, audit, LLM routing |

polanon is not copied into this repository. `pyproject.toml` declares `polanon[ner,judge]`, and pip
fetches it from PyPI, spaCy included, like any other dependency; the Docker image installs it the
same way when it is built. polanon never imports the hub, and `tests/test_layering.py` checks the
installed version for that, and for the promise that importing it pulls in nothing but the
standard library.

A missed value, a false positive or a new detector is a change to polanon, so it goes to
[polanon's repository](https://github.com/boromat/polanon) and reaches the hub in a polanon release.

## Run from source

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"     # fetches polanon and spaCy from PyPI
.venv/bin/python -m spacy download pl_core_news_md
./run.sh
```

`run.sh` checks the environment, creates `.env` with freshly generated keys on the first run, and
starts the hub on http://127.0.0.1:8000 with auto-reload. It tells you the exact command to run if
something is missing, and it never installs system packages or overwrites an existing `.env`.

```bash
./run.sh 8080         # a different port
./run.sh --no-reload  # no file watcher
```

Sign in as `admin` with the password from `ADMIN_PASSWORD` in `.env`, or, when that is empty, from
`data/initial-admin-password`. Then change it from the account page: the admin panel keeps warning
you until you do. Set `LLM_API_KEY` to talk to a provider that needs a key; without a provider you
can still exercise masking, uploads, previews and the admin panel.

**On Windows**, double-click `start.bat` in the checkout, or run it from a terminal. It needs
Python 3.12 or newer from [python.org](https://www.python.org/downloads/); on its first run it
creates `.venv`, installs the hub and the spaCy model and writes `.env` with generated keys, which
takes a few minutes. Then it starts the hub and opens it in the browser. It takes the same port and
`--no-reload` arguments as `run.sh`, plus `--no-browser`.

```bat
start.bat
start.bat 8080 --no-reload
```

The same steps by hand, in PowerShell:

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
python -m spacy download pl_core_news_md
copy .env.example .env     # then set LLM_API_KEY in it
python -m uvicorn polgate.main:app --reload
```

With the environment activated, the commands further down work without their `.venv/bin/` prefix.

For a company deployment, `docker compose up -d` builds the hub from this checkout and starts it.
It reads `.env` when there is one, so copy `.env.example` to `.env` first and set `LLM_API_KEY` in
it; keys left empty are generated into the data volume, as with `docker run`.
`docker compose --profile ollama up -d` adds a local Ollama for the stage-2 judge: set
`JUDGE_BACKEND=ollama` in `.env` and pull the model once with
`docker compose exec ollama ollama pull qwen2.5:1.5b`. Behind HTTPS, set `COOKIE_SECURE=true` in
`.env`. Keep a copy of the vault key (`VAULT_KEY`, or `vault.key` in the data volume) somewhere
other than the server: without it the stored history cannot be read again.

### Upgrading

With Docker, pull the new image and start the container again on the same volume, which keeps
the database, the uploads and the keys:

```bash
docker pull ghcr.io/boromat/polgate:0.5  # or the next minor version's tag
docker rm -f polgate
docker run -d --name polgate -p 127.0.0.1:8000:8000 -v polgate-data:/data \
    -e LLM_API_KEY ghcr.io/boromat/polgate:0.5
```

From a source checkout, `git pull`
and run `.venv/bin/pip install -e ".[dev]"` before restarting, so that a dependency added or raised
since, polanon included, is installed. A column a newer model added is
applied at startup and backfilled with its default, so an existing database keeps working.
`run.sh` stops instead of starting the hub when the schema needs a decision it should not make on
its own, and prints what to run. An entity type a newer release detects is switched on in an
existing policy, unless masking is off, and a name a newer polanon adds to its well-known names
joins the list of names never to mask, unless the administrator had deleted it; the audit trail
records both.

```bash
.venv/bin/python -m polgate.schema     # add what a newer model needs, report anything else
```

### Configuration

| Variable | Meaning |
|---|---|
| `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` | the OpenAI-compatible provider; an empty key sends no `Authorization` header |
| `JUDGE_BACKEND` | stage 2: `mock` (the default, a demo stub that flags two fixed phrases), `ollama` (a local model) or `remote` (the provider above; masked text leaves the network, testing only) |
| `OLLAMA_BASE_URL`, `OLLAMA_JUDGE_MODEL`, `JUDGE_TIMEOUT_SECONDS` | the local judge |
| `VAULT_KEY` | Fernet key; generated into `vault.key` beside the database when empty. Back it up |
| `SECRET_KEY` | signs session cookies; generated into `session.key` when empty. Rotating it signs everyone out |
| `ADMIN_USERNAME`, `ADMIN_PASSWORD` | the first administrator; left empty, a password is generated into `initial-admin-password` |
| `COOKIE_SECURE`, `SESSION_MAX_AGE_DAYS` | cookie hardening and session lifetime |
| `LOGIN_MAX_ATTEMPTS`, `LOGIN_LOCKOUT_MINUTES` | sign-in throttling |
| `PENDING_TURN_TTL_MINUTES` | how long a queued message waits for its stream |
| `HISTORY_BUDGET_CHARS`, `ATTACHMENT_BUDGET_CHARS` | how much conversation and how much of each attached document is replayed per turn |
| `EMBEDDING_MODEL`, `EMBEDDING_BASE_URL`, `EMBEDDING_API_KEY` | the embedding model for the search in long attachments; empty model, search off. Prefer a local endpoint, such as LM Studio at `http://localhost:1234/v1`. With no URL of its own the chat provider is used, with its key; with one, the chat key is never sent there |
| `EMBEDDING_BATCH_SIZE`, `RETRIEVAL_CHUNK_CHARS`, `RETRIEVAL_MAX_CHUNKS_PER_FILE` | passages per embeddings request, passage length, and passages indexed per file or knowledge base document |
| `KNOWLEDGE_BUDGET_CHARS` | characters of knowledge base passages sent per turn, from every published document together |
| `SPACY_MODEL`, `DEFAULT_LANGUAGE` | NER model and the UI language a new visitor gets |
| `ARBITER`, `FASTPDN_DIR` | polanon's arbiter, off by default, and where FastPDN was exported for it, see [below](#more-names-the-arbiter) |

Retention, approval mode, the entity types to mask, the names to always or never mask, whether
long attachments and the knowledge base are searched and how many passages each may send are set in
the admin panel rather than in `.env`, because they are policy rather than deployment.

### More names: the arbiter

The spaCy model misses names it has not seen written that way: a foreign surname after a first
name, a district after a town. polanon's arbiter reads the Polish lines with
[FastPDN](https://huggingface.co/clarin-pl/FastPDN) too, CLARIN-PL's transformer for Polish
names, and lets a regression decide between the two models. On OpenPII's test part it masks
4,031 of 5,255 values whole instead of 3,764, and people 92% of the time instead of 79%, with
fewer words masked that name nobody, and it never masks fewer people or places than the spaCy
model alone; [polanon's README](https://github.com/boromat/polanon#more-names-the-arbiter) gives
the numbers. On the hub's own leak evaluation, which the spaCy model already passes, it changes
nothing and takes about 1.3 times as long.

It is off by default. It holds about 1 GB more memory and needs FastPDN exported once, about
500 MB. polanon does not ship the model, which is CLARIN-PL's and licensed CC-BY-4.0; the export
writes that notice beside it. The export needs torch, transformers and onnx for that one run.

In Docker the image has everything but the export. Make it once into a directory, then mount it:

```bash
mkdir -p fastpdn
docker run --rm --user root -v "$PWD/fastpdn:/out" ghcr.io/boromat/polgate:0.5 sh -c \
    'pip install torch --index-url https://download.pytorch.org/whl/cpu && pip install transformers onnx && python -m polanon.fastpdn --dir /out'
docker run -d --name polgate -p 127.0.0.1:8000:8000 -v polgate-data:/data \
    -v "$PWD/fastpdn:/models/fastpdn:ro" -e ARBITER=true -e LLM_API_KEY ghcr.io/boromat/polgate:0.5
```

From a source checkout, on Python 3.12 to 3.14 (onnxruntime has no wheels for 3.15 yet), install
the extra, export once to `~/.cache/polanon/fastpdn` and set `ARBITER=true` in `.env`, with
`FASTPDN_DIR` if the export is elsewhere; torch, transformers and onnx can go afterwards:

```bash
.venv/bin/pip install -e ".[arbiter]"
.venv/bin/pip install torch --index-url https://download.pytorch.org/whl/cpu
.venv/bin/pip install transformers onnx
.venv/bin/python -m polanon.fastpdn
```

The admin panel's dashboard says when the arbiter masks, and the audit row of each message it
masked says `arbiter`. With `ARBITER=true` and a piece missing,
or with a `SPACY_MODEL` other than `pl_core_news_md`, which the arbiter was fitted with, the hub
masks with the spaCy model alone, as without the arbiter, and the dashboard and `run.sh` say why.

## What this is not

**Foreign documents are covered by format, not by language.** The first real provider run lost
company names, addresses, phones, VAT numbers and Swedish giro accounts from English, UK and Swiss
invoices, and refused five of them outright. `InternationalGuard` now reads those values by their
labels and official shapes, and on the same samples nothing is refused and only city names still
leave. A name in running English or German prose, and any format the rules have never seen, still
depends on a Polish language model that reads those languages poorly.

Places, and names the guards do not know, are detected statistically, so some will be missed —
on polanon's benchmark, detection misses three places in its eleven documents. A surname standing alone in
lowercase, with no first name or form of address next to it, is left to that model, which leans on
capital letters.
Identification by context ("the finance director of the only steelworks in town") is exactly what
stage 2 is for, and a small local model will not catch all of it either. Read
`docs/THREAT_MODEL.md` before relying on this, and `docs/GDPR_NOTES.md` for how it maps to
pseudonymisation. Neither is legal advice, and running this hub does not by itself make an
organisation compliant with anything.

## Development

```bash
.venv/bin/pytest --cov                                    # 98% coverage
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/mypy polgate                                    # strict
.venv/bin/python evals/run.py                             # what reaches the provider
```

Detection is developed and measured in [polanon](https://github.com/boromat/polanon), so this
repository has no benchmark of its own; [`evals/`](evals/README.md) measures what the hub as a whole
lets through to the provider. `CONTRIBUTING.md` has the full quality bar,
`docs/ARCHITECTURE.md` the data flow, `CHANGELOG.md` what changed, and `CLAUDE.md` the rules an AI
assistant should follow when working in this repository.

## License

MIT
