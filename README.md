# imap-tidy

A small headless service that runs next to a self-hosted mail server (built
for poste.io: Haraka + Dovecot + Roundcube) and translates incoming
foreign-language mail into English **on the server**. Roundcube, Thunderbird
and your phone all see the translated version with no plugins or extra steps.

* One container, any number of IMAP accounts (one thread and IMAP IDLE
  connection per account).
* Language is detected locally with `py3langid`; mail you can already read
  never touches a translation API.
* Translators: DeepL, LibreTranslate (self-hosted) or any OpenAI-compatible
  chat endpoint (OpenAI, a local Ollama, ...).
* Originals are never modified (apart from being marked read) or deleted.
* If anything goes wrong the mail is still delivered, untranslated, and you get
  an explanatory message in your inbox.

**Contents:** [How it works](#how-it-works) ·
[Setup](#setup) (Unraid, other Docker hosts) ·
[Configuration](#configuration-reference) ·
[Translators](#translator-options) ·
[HTML replacement](#html-replacement-html_replace) ·
[Logs](#reading-the-logs) · [Errors](#error-reporting) ·
[Troubleshooting](#troubleshooting) · [Development](#development) ·
[Limitations](#known-limitations)

## How it works

```
sender ──► poste.io (Haraka → Dovecot) ──Sieve──► Pending/
                                                     │
                                         imap-tidy (IMAP IDLE)
                                                     │
          ┌──────────────────────────┬───────────────┴───────────────┬──────────────────────────┐
          │ readable (en/skip_langs) │ foreign language              │ failure                  │
          ▼                          ▼                               ▼                          ▼
   INBOX: original, unchanged   INBOX: [de→EN] Translated subject   Originals/:            INBOX: original, unchanged
          tagged $Translated           ┌───────────────────────────┐   untouched original          tagged $TranslateFailed
                                       │ translation (highlighted) │   (marked read)        INBOX: "[imap-tidy] Could
                                       └───────────────────────────┘                                not translate: ..." notice
                                       ──── Original message (de) ────
                                       original body
                                       + original attachments
                                       + original.eml
                                       tagged $Translated
```

For each new message in the watched folder:

1. **Detect** the language from the body (subject as fallback).
2. **Readable** (`skip_langs`, which always includes the target language):
   move it unchanged to `deliver` (or leave it if `watch` == `deliver`) and
   tag it `$Translated`.
3. **Foreign**: translate subject and body and append a new message to
   `deliver`:
   * every original header (From, To, Date, Message-ID, In-Reply-To,
     References, ...) is kept byte-for-byte, so replies and threading work;
     only the MIME headers are regenerated;
   * Subject becomes `[de→EN] <translated subject>`; headers
     `X-Original-Subject`, `X-Translated-From` and `X-Translated-By` are added;
   * the body is `multipart/alternative`: plain text (translation, divider,
     original text) and HTML (highlighted translation, `<hr>`, original HTML
     with its own styles). With `HTML_REPLACE=true` it is instead the original
     HTML with only its text replaced (see
     [HTML replacement](#html-replacement-html_replace));
   * hard line wraps from the sender's mail program (plain text wrapped at
     ~72-78 characters, including `format=flowed`) are undone, so the text
     fills the screen like the original does and the translator gets whole
     sentences;
   * inline images (`cid:` references, e.g. logos and signatures) are embedded
     again, so the original part of the message shows them as received;
   * original attachments are re-attached, plus the untouched original as
     `original.eml` (`attach_original`);
   * the copy keeps the original's flags (except `\Seen`, so it shows as
     unread) and its received date.

   The original is then marked read and moved to `originals`.
4. **Failure** (translator down, broken MIME, anything): the original is
   moved unchanged to `deliver`, tagged `$TranslateFailed`, and an error
   notice is appended to `deliver`. One bad message never stops the account.

The service only ever *appends* to `deliver` and *moves* the original; it never
deletes anything. The `$Translated` / `$TranslateFailed` keywords also stop it
from processing its own output when `watch` and `deliver` are the same folder.
You can search or filter on these keywords in Thunderbird and Roundcube.

## Setup

You don't need to build anything: GitHub Actions publishes the image to
`ghcr.io/boxkutter/imap-tidy:latest` on every push to `main`. You need three
small files:

| File | Contains |
|---|---|
| [`docker-compose.yml`](docker-compose.yml) | the service (image, volume, PUID/PGID) |
| `.env` (from [`.env.example`](.env.example)) | passwords and translator keys |
| `config.yml` (from [`config.example.yml`](config.example.yml)) | accounts, folders, translator |

### Unraid 7 (Compose Manager plugin)

1. Create the config file at `/mnt/user/appdata/imap-tidy/config.yml`
   (over SMB, or `nano` on the Unraid terminal): start from
   [`config.example.yml`](config.example.yml) and fill in your accounts.
   Passwords are written as `password: ${PASS_PERSONAL}`.
2. **Docker → Compose → Add New Stack**, name it `imap-tidy`.
3. **Edit Stack → Compose File**: paste [`docker-compose.yml`](docker-compose.yml)
   as is.
4. **Edit Stack → Env File**: paste [`.env.example`](.env.example) and fill
   in the passwords (`PASS_PERSONAL=...`, matching the names in `config.yml`)
   and translator settings. Put every value **in single quotes**: otherwise
   compose treats `$` as a variable and ` #` as a comment and silently changes
   your password.
5. **Compose Up**, then open the stack's logs.

To change the config later, edit `config.yml` and restart the container.
Changes to `.env` (passwords, `HTML_REPLACE`, ...) need **Compose Up**, not a
restart: only that recreates the container with the new environment, and the
startup log shows the effective values (`html_replace=True`).
To update to a new version: **Compose Pull**, then **Compose Up** (the
startup log shows the version).

State (one small JSON file per account) goes in
`/mnt/user/appdata/imap-tidy/state`, owned by `nobody:users` (99:100);
set `PUID`/`PGID` in the compose file for another owner.

If the image is private (it is when the repo is private and nobody changed
it), either make the package public (GitHub → your profile → Packages →
imap-tidy → Package settings → Change visibility) or run once on the Unraid
terminal `docker login ghcr.io -u boxkutter` with a personal access token
that has `read:packages`.

### Any other Docker host

Same three files: put `docker-compose.yml` and `.env` in a folder, change the
volume path `/mnt/user/appdata/imap-tidy` to a local folder, and put
`config.yml` in that folder. Then `docker compose up -d && docker compose logs -f`.

To build from source instead of pulling, replace `image:` with
`build: https://github.com/boxkutter/imap-tidy.git#main` (or `build: .` in a
clone).

To update later: `docker compose pull && docker compose up -d`. The image is
published as `ghcr.io/boxkutter/imap-tidy:latest` (every push to `main`),
`:<short-sha>` (every push) and `:X.Y.Z` (when a `vX.Y.Z` tag is pushed); pin
a tag in `docker-compose.yml` if you want updates to be deliberate.

### Alternative: config inline in the compose file

Compose (v2.23+) can carry the config itself, so there is no `config.yml` to
manage. Add to the service:

```yaml
    configs:
      - source: imap-tidy
        target: /config.yml
```

and at the end of the file:

```yaml
configs:
  imap-tidy:
    content: |
      translator:
        provider: libretranslate
      accounts:
        - name: personal
          host: mail.example.com
          user: me@example.com
          password: $${PASS_PERSONAL}
```

Two gotchas: write `$${VAR}` (double `$`) so compose leaves it for
imap-tidy to fill in, and keep the indentation: every config line must
be indented further than `content: |`. Editors (including Unraid's) tend to
strip indentation on paste, which gives the error
`additional properties 'accounts', 'defaults', 'translator' not allowed`.
A `/config.yml` takes precedence over `/data/config.yml`.

### Notes

* `host` is whatever name reaches Dovecot's IMAP port from the container:
  your public mail hostname works everywhere. If poste.io uses a self-signed
  certificate set `verify_tls: false` (prefer fixing the certificate).
* By default only mail arriving **after** the first start is processed. Set
  `process_existing: true` (once) to also process what is already in the
  watched folder (first run only; to redo it later, see
  [Troubleshooting](#troubleshooting)).
* Container paths: `/data` (state in `/data/state`), config read from
  `/data/config.yml` (or `/config.yml` if present); override with `CONFIG`, `DATA_DIR`,
  `STATE_DIR`. The container starts as root only to `chown` the state dir,
  then runs as `PUID:PGID`.

### Recommended: Sieve rule so clients never see untranslated mail

With the **Sieve setup** new mail is filed into `Pending` by the server, the
service processes it and puts the result in `INBOX`. Your clients only ever
see the finished message (one notification, no flicker).

1. Start the service once; it creates the `Pending` and `Originals` folders.
2. In Roundcube: **Settings → Filters**, add a filter to your filter set:
   * Filter name: `Hold for translation`
   * Scope: **all messages**
   * Action: **Move message to** → `Pending`
3. Move it to the **top** of the filter list and make sure it is enabled.
   (Rules you want applied to the *translated* mail, such as moving
   newsletters to a folder, will not see it: they run before translation.
   Spam rules that file to Junk should stay above this one so spam is not
   translated.)
4. In the config keep `watch: Pending` and `deliver: INBOX` (the defaults).

The equivalent raw Sieve script, if you prefer to edit it directly:

```sieve
require ["fileinto"];
fileinto "Pending";
stop;
```

If the service is stopped, mail waits in `Pending` until it is back (anything
that arrived while it was down is picked up on restart). Remove the filter to
go back to normal delivery.

### Simple setup: no Sieve

Set `watch: INBOX` and `deliver: INBOX` for the account. New mail lands in
INBOX as usual; within a second or two foreign mail gets a translated copy in
INBOX and the original is moved to `Originals`. Your phone may notify twice.

## Configuration reference

`config.yml` (see [`config.example.yml`](config.example.yml)). Unknown keys
are rejected, so typos fail at startup instead of being silently ignored.

| Key | Where | Default | Meaning |
|---|---|---|---|
| `translator.provider` | translator | `deepl` | `deepl`, `libretranslate` or `llm` |
| `translator.target_lang` | translator | `en` | Language to translate into |
| `translator.max_chars` | translator | `30000` | Longer bodies are truncated before translation |
| `name` | account | required | Label used in logs; must be unique |
| `host` | account | required | IMAP server |
| `port` | account / defaults | `993` | IMAPS port (TLS is always used) |
| `user`, `password` | account | required | Login; use `${VAR}` for the password |
| `verify_tls` | account / defaults | `true` | Set `false` only for self-signed certificates |
| `watch` | account / defaults | `Pending` | Folder watched for new mail |
| `deliver` | account / defaults | `INBOX` | Where translated, readable and failed mail goes |
| `originals` | account / defaults | `Originals` | Where originals of translated mail are kept |
| `skip_langs` | account / defaults | `[en]` | ISO 639-1 codes you read; the target language is always included |
| `likely_langs` | account / defaults | `[]` | Languages you expect to receive, e.g. `[sv]`. When detection is unsure (short or ambiguous text), these win over exotic look-alikes, and they are given to the translator as the source language instead of letting it guess |
| `attach_original` | account / defaults | `true` | Attach the untouched original as `original.eml` |
| `process_existing` | account / defaults | `false` | On first run, also process mail already in `watch` |

Every key marked "account / defaults" can be set under `defaults:` (applies
to all accounts) and overridden on any account. An override **replaces** the
default for that account (lists are not merged). The `translator:` section
is global: all accounts share one translator.

```yaml
defaults:
  skip_langs: [en]
  likely_langs: [sv]

accounts:
  - name: personal
    host: mail.example.com
    user: me@example.com
    password: ${PASS_PERSONAL}      # uses all defaults

  - name: work
    host: mail.example.com
    user: me@work-domain.com
    password: ${PASS_WORK}
    skip_langs: [en, sv]            # replaces [en]: Swedish passes through here
    likely_langs: [fi]              # replaces [sv]
    watch: INBOX                    # simple setup for this account only
```

Any string may contain `${VAR}`, expanded from the environment (`.env`); an
undefined variable is a startup error.

Environment variables (`.env`):

| Variable | Used for |
|---|---|
| `HTML_REPLACE` | `true` / `false` (default). Replace the text inside the original HTML instead of showing the translation above it; see [HTML replacement](#html-replacement-html_replace) |
| `LOG_LEVEL` | `DEBUG`, `INFO` (default), `WARNING`, `ERROR` |
| `PUID`, `PGID` | User/group the service runs as and owns the state files (default 99/100) |
| `DEEPL_API_KEY`, `DEEPL_URL` | DeepL key; URL defaults to the free API (`https://api-free.deepl.com/v2/translate`), Pro is `https://api.deepl.com/v2/translate` |
| `LT_URL`, `LT_API_KEY` | LibreTranslate base URL (default `http://libretranslate:5000`), optional key |
| `LLM_URL`, `LLM_MODEL`, `LLM_API_KEY` | OpenAI-compatible base URL and model (both required), optional key |
| your `PASS_*` names | IMAP passwords referenced from `config.yml` |

## Translator options

| `provider` | Needs | Notes |
|---|---|---|
| `deepl` | `DEEPL_API_KEY` (free tier: 500k chars/month) | Best quality for the effort. Default. |
| `libretranslate` | `LT_URL` pointing at your LibreTranslate (or uncomment the service in `docker-compose.yml`) | Fully self-hosted; nothing leaves your server. |
| `llm` | `LLM_URL`, `LLM_MODEL`, optional `LLM_API_KEY` | Any `/v1/chat/completions` endpoint. Local Ollama: `LLM_URL=http://ollama:11434/v1`, `LLM_MODEL=qwen2.5:7b`, no key. |

Every translator call has a timeout and is retried once (after 2 s) on
network errors, timeouts, HTTP 429 and 5xx. Other errors (e.g. a wrong API
key, HTTP 403) fail immediately.

With DeepL you can set `target_lang: en-gb` or `en-us` for a specific variant.

**Using an existing LibreTranslate server:** set `LT_URL` to its LAN address,
e.g. `LT_URL='http://192.168.1.10:5000'` (not `localhost`: inside the
container that is the container itself), plus `LT_API_KEY` if you started it
with `--api-keys`. If you limit languages with `LT_LOAD_ONLY`, include `en`
and every language you receive. Keep `max_chars` below LibreTranslate's
`--char-limit` if you set one, and consider `max_chars: 10000` on a CPU-only
server so long newsletters don't hit the 120 s request timeout. Quick test
from the Unraid terminal:

```bash
docker exec imap-tidy python -c "import requests; print(requests.post('http://192.168.1.10:5000/translate', json={'q':'God morgon, hur mår du?','source':'auto','target':'en','format':'text'}, timeout=60).json())"
```

**Language detection:** detection runs locally first. With `likely_langs`
set (e.g. `[sv]`), a mail detected as one of those languages is sent to the
translator with that source language; otherwise the translator detects it
itself (LibreTranslate on the body, so a short subject can't mislead it).

## HTML replacement (`HTML_REPLACE`)

By default a translated message shows the translation in a highlighted box
with the original below it. Set `HTML_REPLACE=true` in `.env` and run **Compose Up**
(a plain restart does not re-read `.env`) to get a message that **looks like the original, with the text
translated**: the HTML is kept as is (layout, fonts, colours, images, links)
and only the visible text is swapped.

* Applies to mail that has an HTML part. Plain-text-only mail, and HTML with
  no translatable text, use the default layout.
* The plain-text part is derived from the translated HTML. There is no banner
  or embedded original; the subject still carries the `[de→EN]` tag, and the
  untouched original is in `original.eml` (`attach_original`) and in `originals`.
* Text is translated node by node, so a sentence split by `<b>`/`<a>` is sent
  in pieces; this can read slightly less smoothly than the default mode. Text
  inside scripts, styles, comments (including Outlook `<!--[if mso]>` blocks),
  `alt`/`title` attributes and text baked into images is not translated.
* Inside `<pre>` blocks each line is translated on its own, so indentation,
  blank lines and line breaks survive. Lines laid out in columns (runs of three
  or more spaces, or tabs) are left as they are to keep the alignment.
* Many small texts are sent per mail (in batches of 40, repeated texts once).
  This suits DeepL best; LibreTranslate makes one request per text, and the
  `llm` provider may occasionally return the wrong number of sections for a
  batch, which makes that mail fail over to the untranslated delivery.
* `max_chars` limits the total text translated; the rest stays in the original
  language.

## Reading the logs

Everything goes to stdout: `docker compose logs -f imap-tidy`. Each line
carries the account name (`[main]` for startup):

```
INFO    [main] imap-tidy 1.4.0 starting: translator=libretranslate target=en max_chars=30000 html_replace=False, 2 account(s)
INFO    [main] account personal: user=me@example.com host=mail.example.com:993 watch=Pending deliver=INBOX originals=Originals skip_langs=en likely_langs=sv ...
INFO    [personal] connecting to mail.example.com:993 as me@example.com
INFO    [personal] connected; watching Pending (last uid 1203, uidvalidity 1791537148)
INFO    [personal] uid 1204: libretranslate responded in 1.8s
INFO    [personal] uid 1204: translated de→en: Treffen am Donnerstag
INFO    [personal] uid 1205: language=en, pass-through: Meeting Thursday
WARNING [personal] translator request failed (...: HTTP 503: ...), retrying in 2s
ERROR   [personal] uid 1206: FAILED (...: HTTP 503: ...): Rechnung März
                   <full traceback>
ERROR   [work] IMAP error: abort: socket error: EOF; reconnecting in 5s
```

* `pass-through`: readable language, delivered unchanged.
* `translated`: translated copy delivered, original filed in `Originals`.
* `FAILED`: delivered untranslated with `$TranslateFailed`; a notice was
  appended to the inbox (see below).
* `LOG_LEVEL=DEBUG` adds IMAP IDLE responses and connection tracebacks.

## Error reporting

Errors that concern a message reach your inbox, not just the logs:

* **Per message**: a message from `imap-tidy <imap-tidy@<host>>`
  with subject `[imap-tidy] Could not translate: <subject>` is appended
  to the account's `deliver` folder. It contains the account, UID, the
  original From/Subject/Date, the error and traceback.
* **Translator outage**: after 3 consecutive translator failures on an
  account, one "Translator is failing; notices paused" message is sent and
  further notices for that account are suppressed (and logged as such) until a
  translation succeeds again. Mail keeps flowing, untranslated and tagged.
* **Startup / config errors** are logged and the process exits with status 2;
  `restart: unless-stopped` retries. Fix the config and it starts.
* **IMAP connection errors** (server down, wrong password) are logged and
  retried with exponential backoff from 5 s up to 5 minutes. They obviously
  cannot be reported by mail.

## Troubleshooting

| Symptom (in `docker logs imap-tidy`) | Cause and fix |
|---|---|
| `environment variable ${PASS_X} is not set` | `config.yml` refers to `${PASS_X}` but `.env` does not define it. Add it, or remove/comment out the account that uses it. Commented-out lines in `config.yml` are ignored. Then **Compose Up**: a restart does not re-read `.env`. |
| `config file not found: /data/config.yml` | The host folder mounted at `/data` has no `config.yml` (wrong folder, or the file is named differently). Check `docker exec imap-tidy ls -la /data`. |
| Changes to `config.yml` have no effect | A `/config.yml` (inline compose config) takes precedence over `/data/config.yml`; also check the `CONFIG` variable. Edit the one actually in use, then restart. |
| `html_replace=False` after setting `HTML_REPLACE=true` | The container was not recreated. Run **Compose Up**; the startup line shows the effective value. |
| Startup line lacks a setting you expect | You are running an older image. **Compose Pull**, then **Compose Up**, and check the version in the startup line. |
| `state directory ... is not writable` | The appdata folder is not writable by `PUID:PGID` (default 99:100). Fix the owner or set `PUID`/`PGID`. |
| `connected; watching ...` but nothing happens to mail already there | By design: only mail arriving after the first start is processed. To reprocess, see below. |
| Repeated `IMAP error ... reconnecting` | Wrong host, port or password, or the server is down. Retries back off up to 5 minutes. |

**Reprocessing mail already in the watched folder:** `process_existing: true`
only applies when there is no saved position. Later, stop the container, set
`"last_uid": 0` in `state/<host>_<user>.json`, and start it. Everything still
in the watched folder is then processed again.

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest
STATE_DIR=./state python -m imap_tidy config.yml     # run locally
```

The tests cover language detection, message building, config loading and
validation, HTML text replacement, translator HTTP clients (mocked) and the pass-through / translate
/ failure logic against an in-memory fake IMAP server.

Layout: `imap_tidy/config.py` (config + validation),
`translators.py`, `message.py` (detection, building messages),
`htmlreplace.py` (HTML_REPLACE: swap text nodes, keep markup), `worker.py`
(one IMAP account), `__main__.py` (entrypoint, logging, threads).

## Known limitations

* **Truncation**: bodies longer than `max_chars` are cut before translation;
  the translation says `[… truncated for translation …]` and the full original
  is still shown below it.
* By default only the **text** of the mail is translated (the plain-text
  part, or text extracted from HTML) and the translated block loses the
  original formatting; set `HTML_REPLACE=true` to keep the HTML layout.
* Very **short mail** (under ~20 characters of body and subject) cannot be
  identified reliably and is treated as readable.
* Language detection decides per message; a mostly-English mail quoting a
  long foreign text may be passed through, and vice versa.
* Only implicit TLS (IMAPS, usually port 993) is supported, not STARTTLS on 143.
* With the Sieve setup, rules that should act on the *translated* mail
  must be applied in your client, because server-side filters run first.
* Mail is processed in UID order, one message at a time per account; a slow
  translator delays the rest of that account's queue.

## License

[MIT](LICENSE).
