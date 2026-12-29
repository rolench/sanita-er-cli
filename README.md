# sanita-er: the Emilia-Romagna health portals, from the command line

[![CI](https://github.com/rolench/sanita-er-cli/actions/workflows/ci.yml/badge.svg)](https://github.com/rolench/sanita-er-cli/actions/workflows/ci.yml)
[![CodeQL](https://github.com/rolench/sanita-er-cli/actions/workflows/codeql.yml/badge.svg)](https://github.com/rolench/sanita-er-cli/actions/workflows/codeql.yml)
[![Upstream](https://github.com/rolench/sanita-er-cli/actions/workflows/upstream.yml/badge.svg)](https://github.com/rolench/sanita-er-cli/actions/workflows/upstream.yml)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14-blue)](pyproject.toml)
[![License](https://img.shields.io/badge/license-Apache--2.0-green)](LICENSE)

`sanita-er` is a command-line interface for the two health portals of **Emilia-Romagna**: the
[Fascicolo Sanitario Elettronico](https://www.fascicolo-sanitario.it/fse20/) (FSE) and
[CUPWeb](https://www.cupweb.it/). It lists and downloads your medical **documents**, shows
**prescriptions**, **appointments** and **payments**, finds **which facilities have a free slot and
when**, **watches** until one opens near you, and prepares **bookings**: for you and for the people who
delegated you. It is meant for **people** and for **AI agents** (Claude Code, Gemini CLI, Codex,
scripts). Output is predictable JSON.

**Nothing is changed by surprise.** A command that would book, cancel or modify only prints a *plan*;
`sanita-er confirm CODE` carries it out, once, within ten minutes, and only if you
[turned changes on](#turning-changes-on): they are experimental and off by default. The CLI works on **your own
session**, after you sign in yourself with SPID or CIE, and everything stays on your computer.

> **Unofficial.** Not affiliated with or endorsed by Regione Emilia-Romagna, Lepida or any health
> authority. There is no public API: the CLI uses what the websites use for a signed-in user, so a
> redesign can break it (a weekly workflow checks what can be checked anonymously).
> Nothing here is medical or legal advice.

```console
$ sanita-er slots 080A0XXXXXXXXXX --province MO
DATE        DAYS  FACILITY                       MUNICIPALITY         PROV  UNIT
2026-11-06  4     OSPEDALE BETA POLIAMBULATORI   Modena               MO    MO ESAME OSP BETA
2026-11-11  9     CASA DI CURA GAMMA             Castelfranco Emilia  MO    CC GAMMA CASTELFRANCO - ESAME

$ sanita-er watch 080A0XXXXXXXXXX --province MO --every 10m
{"event":"start","at":"2026-11-02T10:00:00+01:00","nre":"080A0XXXXXXXXXX","interval":600,"mode":"first"}
{"event":"poll","at":"2026-11-02T10:00:00+01:00","poll":1,"state":"closed","total":0,"matches":0,"earliest":null}
{"event":"poll","at":"2026-11-02T10:11:10+01:00","poll":2,"state":"open","total":13,"matches":2,"earliest":"2026-11-06"}
{"event":"match","at":"2026-11-02T10:11:10+01:00","poll":2,"changed":false,"count":2,"slots":[{"facility":"OSPEDALE BETA POLIAMBULATORI",...}]}
```

(Prescription numbers and facilities in the examples are invented.)

## Features

- **Documents.** List by category and date, read the details, download one or all of them.
- **The whole region.** `slots --authority all` asks every AUSL; `bookings list` covers all eight.
- **Two-step changes, off by default.** Book, cancel, join a waiting list, annotate a document: first
  the plan, then your confirmation, if you [turned changes on](#turning-changes-on). A change is never
  retried automatically.
- **Where and when.** The first free slot of every facility for a prescription (`sanita-er slots`),
  sorted by date, with the unit, the address-derived municipality and province, and how many days away
  it is.
- **A link to book it yourself.** With the free slots you get `bookingUrl`, the start of the official
  booking: sign in, pick the prescription and the facility shown. No link leads to a single slot, and
  the slot is not held for you.
- **A precise "near me".** CUPWeb publishes the address of each unit. The area filters use its
  municipality and province, not a word in the name, which can mislead.
- **Watch until it opens.** `sanita-er watch` polls every few minutes (never below five, with
  jitter), prints one JSON event per reading, alerts you when a slot matches, can run your own command,
  and can keep an NDJSON record of how availability evolves.
- **The waiting target.** `--within-target` keeps only slots inside the maximum waiting time of the
  prescription's priority class (U, B, D, P); `sanita-er info` explains the classes and the
  guarantee path (*percorso di tutela*).
- **Honest about phone-only services.** When CUPWeb says a service is not bookable online, you get
  `bookableOnline: false` and the channels to use (such as the regional toll-free number), instead of a watcher that waits forever.
- **Delegations.** `--as "NAME"` acts for a person who delegated you; `actingAs` always says for
  whom the answer is.
- **Safe with your data.** Sessions and downloads are stored `0600` (on Windows, with the permissions
  of your user folder); tokens and cookies are never
  printed and are sent only to the service they belong to. Doctor, exemption and diagnostic question are hidden unless you ask for `--full`.
- **Agent-friendly:**
  - JSON when piped, NDJSON events for long-running commands
  - `--fields` to trim output
  - stable exit codes (`2` = sign in again, `6` = watch found nothing)
  - JSON errors with hints
  - `sanita-er schema` introspection
  - a ready-made [agent skill](skills/sanita-er/SKILL.md) and a Claude Code plugin

## Install

Requires Python 3.11+. The only dependencies are `click` and `requests`; reading the session from
Chrome needs the small `browser` extra (`websocket-client`).

```bash
pipx install "sanita-er-cli[browser] @ git+https://github.com/rolench/sanita-er-cli"
# or, from a checkout:  uv sync && uv run sanita-er --help
sanita-er doctor     # checks your setup and that the services look as the CLI expects
```

## Quick start

```bash
sanita-er auth login                  # opens Chrome: one sign-in with SPID or CIE for both services
sanita-er documents list -c REFERTI
sanita-er documents download 123456 -o ~/referti
sanita-er prescriptions list          # the numbers (NRE) to use below
sanita-er slots 080A0XXXXXXXXXX       # every facility with its first free slot
sanita-er slots 080A0XXXXXXXXXX --province MO --within-target --kind visit
sanita-er watch 080A0XXXXXXXXXX --province MO --every 10m --for 3d
sanita-er appointments 080A0XXXXXXXXXX --authority modena   # day, time and slot code
sanita-er book 080A0XXXXXXXXXX --slot CODE                   # prints the plan, sends nothing
sanita-er confirm CODE                                       # books it, if changes are on
```

`auth login` starts Chrome with a profile of its own (your everyday profile is untouched), waits
until both services accept the sign-in, saves the sessions, and closes that Chrome. If you prefer, copy a
`JSESSIONID` from a browser you are already signed in with and run `sanita-er auth import`.

## Commands

| Command | What it does |
|---|---|
| `auth login` / `import` / `status` / `logout` | Sign in through Chrome (SPID/CIE) or import a cookie; check or drop the session |
| `documents list` / `show` / `download` / `categories` | Medical documents of the FSE |
| `documents exports` / `download-export` | Bulk archives already requested |
| `prescriptions list` | Prescriptions that can be booked |
| `slots NRE` | First free slot of every facility: by area (CUPWeb), or in any AUSL with `--authority` (FSE) |
| `watch NRE` | Poll `slots` every few minutes until one matches; NDJSON events, notification, `--exec`, `--log` |
| `bookings list` / `history` / `document`, `waitlists list` | Appointments, their sheets, waiting lists |
| `profile show`, `delegations list`, `notifications settings` | Family doctor and hours, consents, people you can act for |
| `activity list`, `payments list` / `receipt` | Who accessed the record; payments and receipts |
| `appointments NRE` | Bookable days and times in one AUSL (*not yet exercised on the real service*) |
| `book`, `bookings cancel`, `waitlists join` / `leave`, `documents mark` / `note` / `request-export` | **Prepare** a change and print the plan |
| `confirm CODE` | **Carry out** a plan ([off by default](#turning-changes-on)) |
| `info priorities` / `channels` / `rights` / `deadline` | Priority classes, where to turn, the guarantee path, the latest date for a class |
| `emergency list` / `show NAME` | Patients waiting now in the emergency departments (PS) of Romagna, Ferrara and Bologna, by colour code; average wait for Romagna only. No login. Indicative: in an emergency call 112 or 118 |
| `cau list` | The CAU, for minor urgent problems: address, hours, open now (`--open`), by province or nearest to a town (`--near PLACE`). No login. No waits: only the app *Pronto Soccorso Romagna* shows them, for Romagna |
| `cau when` | When to choose a CAU and when to call 112 instead: the region's own examples, not a triage |
| `mcp` | Run as an [MCP server](#mcp-server) |
| `doctor`, `schema`, `config show` / `init` | Setup check, command introspection for agents, configuration |

Global options (`-f`, `--fields`, `--debug`) go **before** the command. `sanita-er schema` prints the
exact options of every command.

### What has been tested, and what has not

The reading commands were checked against the real services, delegations included. **The changes were not**: `confirm` is tested on simulated answers only, with requests
rebuilt from the public code of the web app, and so is `appointments`. The first time you book, check
the result on the website.

Left to the website on purpose: consents, giving or revoking delegations, changing doctor, exemptions,
contacts, uploading or deleting documents, moving an appointment, paying.

### Turning changes on

`confirm` refuses to send anything until you write this in `config.toml` (`sanita-er config show`
says where it is):

```toml
[changes]
enabled = true
```

There is no environment variable or option for it, on purpose. A mistake here can cost somebody an
appointment: turn it on only if you accept that, and check every result on the website.

## Output and exit codes

stdout carries data only: JSON when it is not a terminal, a table on a terminal. Errors are one JSON
object on stderr with `exitCode`, `reason`, `message` and, usually, a `hint`.

| Code | Meaning |
|---|---|
| 0 | Ok (for `watch`: a slot matched) |
| 1 | Service or network error; with `outcomeUnknown`, check before repeating |
| 2 | Setup needed: no session, or it expired. Run `sanita-er auth login` |
| 3 | Invalid input (NRE, province, date, duration, person) |
| 4 | Blocked by a safety rule (changes are off, interval below five minutes, plan expired or already used) |
| 5 | Internal error (re-run with `--debug`) |
| 6 | `watch` ended without a match |

## Configuration

`sanita-er config init` writes a commented `config.toml`:

```toml
[defaults]
provinces = ["MO"]     # default area for `slots` and `watch`

[watch]
interval = "10m"       # never below 5m
notify = "auto"        # auto | desktop | bell | none

[changes]
enabled = false        # true lets `confirm` send real changes
```

Environment variables override it, except `[changes]`: `SANITA_ER_FORMAT`, `SANITA_ER_PROVINCES`, `SANITA_ER_NOTIFY`,
`SANITA_ER_CHROME`, `SANITA_ER_CONFIG_DIR`, `SANITA_ER_STATE_DIR`. `SANITA_ER_DOWNLOAD_DIR` is the folder for
downloads when `--out` is not given.

## MCP server

> **Experimental, on the `mcp` branch only, and not yet tried in real use.** The MCP server, local and remote, has only been checked with automated tests and test clients. Please [report](https://github.com/rolench/sanita-er-cli/issues) what does not work.

The same commands are available as an [MCP](https://modelcontextprotocol.io/) server, for Claude Code, Claude Desktop, OpenAI Codex, Google Antigravity, Gemini CLI, Cursor and other clients:

```bash
pipx install --force "sanita-er-cli[browser,mcp] @ git+https://github.com/rolench/sanita-er-cli@mcp"
claude mcp add --scope user sanita-er -- sanita-er mcp      # Claude Code
codex mcp add sanita-er -- sanita-er mcp                    # OpenAI Codex
```

For the others, add a stdio server with command `sanita-er` (its full path, if the client does not
find it) and argument `mcp`. `sanita-er mcp --list-tools` prints the tools. If an agent can already
run shell commands, the [skill](skills/sanita-er/SKILL.md) is enough: use one or the other.

- **It reads, and it prepares.** Documents, prescriptions, slots, appointments, payments, emergency
  departments and CAU, for you or for who delegated you. Bookings, cancellations and waiting lists
  stop at the plan.
- **`confirm` is not a tool.** No model can send a change through MCP: you read the plan, then run
  `sanita-er confirm CODE` in a terminal within ten minutes.
- **Signing in and `watch`** stay on the command line too.
- **Downloads** go to `~/sanita-er`, or to `SANITA_ER_DOWNLOAD_DIR`: the model cannot choose the
  folder.
- **What the model reads goes to its provider,** and here it is health data. Decide whether you want
  that before connecting a client.

### On a server

`sanita-er mcp --http` (extra `remote`, or the `Dockerfile`) serves claude.ai, ChatGPT or another
computer. It offers only public information, without any health data: `emergency`, `cau` and `info`.
Beyond localhost it refuses to start without authentication:

| Variable | Meaning |
|---|---|
| `SANITA_ER_MCP_TOKEN` | A bearer token of at least 32 random characters (`openssl rand -hex 32`) |
| `SANITA_ER_MCP_OAUTH` | `google` or `github`, instead of the token or with it |
| `SANITA_ER_MCP_OAUTH_CLIENT_ID`, `SANITA_ER_MCP_OAUTH_CLIENT_SECRET` | The OAuth application |
| `SANITA_ER_MCP_ALLOWED_USERS` | Who may sign in: e-mail addresses (Google), user names or numeric ids (GitHub; a name made only of digits is not accepted) |
| `SANITA_ER_MCP_PUBLIC_URL` | The https address of the server, without a path |

## Privacy and safety

- Everything is local. There is no telemetry and nothing is sent anywhere but the two portals.
  `emergency` and `cau` read public pages of the health authorities and of the region, anonymously;
  the place given to `--near` stays on your computer.
- Prescriptions, appointments and waiting lists are health data. Treat saved pages (`--save-html`)
  and the `--log` file accordingly.
- Polling is slow on purpose: CUPWeb serves a whole region. Use `watch`, not a tight loop.

## Terms of the services

- **FSE and CUPWeb.** Your use is subject to their terms, including any shown after you sign in:
  automating your own account is your responsibility. Use it only for yourself and for the people who
  delegated you, on your own computer. If their operator forbids automated access, stop using it.
- **Emergency figures.** They belong to the health authorities. AUSL Ferrara allows
  [personal, non-commercial use only](https://www.ausl.fe.it/licenza-e-attribuzione), unmodified and
  naming "AUSL Ferrara"; AUSL della Romagna asks to
  [name the source](https://www.auslromagna.it/note-legali). Every answer carries its source.
- **The Apache-2.0 license covers this code only,** not the data, names or logos of the services.
- **For the operators.** The User-Agent names this project. If it causes you a problem, open an issue:
  it will be changed or withdrawn.

## Limits

- **Phone-only services.** Many services, especially follow-up visits, are not bookable online at all.
  `slots` tells you; a watcher cannot change that.
- **Sessions end.** The FSE one lasts an hour at most. On CUPWeb, regular polling should keep CUPWeb's idle timeout from firing, but this has not
  been measured over days and the absolute limit is not documented. Signing in with SPID or CIE
  cannot be automated: when the session ends, `watch` stops with exit code 2 and you sign in again.
- **`watch` follows CUPWeb,** so it sees your own authority only. For the others use
  `slots --authority`, which has no addresses.
- **Page-based.** There is no public API: a change in the portals can break a command.

## License

[Apache-2.0](LICENSE)
