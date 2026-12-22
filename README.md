# sanita-er: free slots on CUPWeb, from the command line

[![CI](https://github.com/lore2601/sanita-er-cli/actions/workflows/ci.yml/badge.svg)](https://github.com/lore2601/sanita-er-cli/actions/workflows/ci.yml)
[![CodeQL](https://github.com/lore2601/sanita-er-cli/actions/workflows/codeql.yml/badge.svg)](https://github.com/lore2601/sanita-er-cli/actions/workflows/codeql.yml)
[![Upstream](https://github.com/lore2601/sanita-er-cli/actions/workflows/upstream.yml/badge.svg)](https://github.com/lore2601/sanita-er-cli/actions/workflows/upstream.yml)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14-blue)](pyproject.toml)
[![License](https://img.shields.io/badge/license-Apache--2.0-green)](LICENSE)

`sanita-er` is a command-line interface for [CUPWeb](https://www.cupweb.it/), the online booking
portal of the **Emilia-Romagna** health service (SSN). Given the number of a prescription (the
*NRE*), it shows **which facilities have a free slot and when**, filtered by province, municipality
or facility, and it can **watch** that list every few minutes until a slot appears in your area. It is
meant for **people** who are tired of reloading the portal and for **AI agents** (Claude Code, Gemini
CLI, Codex, scripts). Output is predictable JSON.

It is **read-only**: it never books, moves or cancels an appointment. It works on **your own
session**, after you sign in yourself with SPID or CIE, and everything stays on your computer.

> **Unofficial.** Not affiliated with or endorsed by Regione Emilia-Romagna, Lepida or any health
> authority. CUPWeb has no public API: the CLI reads the pages a signed-in user sees, so a redesign of
> the portal can break it (a weekly workflow checks the assumptions that can be checked anonymously).
> Nothing here is medical or legal advice.

```console
$ sanita-er slots 080A0XXXXXXXXXX --province MO
DATE        DAYS  FACILITY                         MUNICIPALITY         PROV  UNIT
2026-11-06  4     OSPEDALE BETA POLIAMBULATORI   Modena               MO    MO ESAME OSP BETA
2026-11-11  9     CASA DI CURA GAMMA  Castelfranco Emilia  MO    CC GAMMA CASTELFRANCO - ESAME

$ sanita-er watch 080A0XXXXXXXXXX --province MO --every 10m
{"event":"start","at":"2026-11-02T10:00:00+01:00","nre":"080A0XXXXXXXXXX","interval":600,"mode":"first"}
{"event":"poll","at":"2026-11-02T10:00:00+01:00","poll":1,"state":"closed","total":0,"matches":0,"earliest":null}
{"event":"poll","at":"2026-11-02T10:11:10+01:00","poll":2,"state":"open","total":13,"matches":2,"earliest":"2026-11-06"}
{"event":"match","at":"2026-11-02T10:11:10+01:00","poll":2,"changed":false,"count":2,"slots":[{"facility":"OSPEDALE BETA POLIAMBULATORI",...}]}
```

(The examples use an invented prescription number.)

## Features

- **Where and when.** The first free slot of every facility for a prescription (`sanita-er slots`),
  sorted by date, with the unit, the address-derived municipality and province, and how many days away
  it is.
- **A precise "near me".** CUPWeb publishes the address of each unit. The area filters use its
  municipality and province, not a word in the name, which can mislead.
- **Watch until it opens.** `sanita-er watch` polls every few minutes (never below five, with
  jitter), prints one JSON event per reading, alerts you when a slot matches, can run your own command,
  and can keep an NDJSON record of how availability evolves.
- **The waiting target.** `--within-target` keeps only slots inside the maximum waiting time of the
  prescription's priority class (U, B, D, P); `sanita-er info` explains the classes and the
  guarantee path (*percorso di tutela*).
- **Honest about phone-only services.** When CUPWeb says a service is not bookable online, you get
  `bookableOnline: false` and the channels to use (the regional toll-free number, the AUSL Romagna
  open-agendas address), instead of a watcher that waits forever.
- **Delegations.** `--as N` acts for a person you hold a delegation for; `actingAs` always says for
  whom the answer is.
- **Safe with your data.** The session cookie is stored `0600`, never printed and sent only to
  `cupweb.it`. Doctor, exemption and diagnostic question are hidden unless you ask for `--full`.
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
pipx install "sanita-er-cli[browser] @ git+https://github.com/lore2601/sanita-er-cli"
# or, from a checkout:  uv sync && uv run sanita-er --help
sanita-er doctor     # checks your setup and that CUPWeb still looks as the CLI expects
```

## Quick start

```bash
sanita-er auth login                  # opens Chrome on CUPWeb: sign in with SPID or CIE
sanita-er slots 080A0XXXXXXXXXX       # every facility with its first free slot
sanita-er slots 080A0XXXXXXXXXX --province MO --within-target --kind visit
sanita-er watch 080A0XXXXXXXXXX --province MO --every 10m --for 3d
```

`auth login` starts Chrome with a profile of its own (your everyday profile is untouched), waits
until CUPWeb accepts the session, saves it, and closes that Chrome. If you prefer, copy a
`JSESSIONID` from a browser you are already signed in with and run `sanita-er auth import`.


## Commands

| Command | What it does |
|---|---|
| `auth login` / `import` / `status` / `logout` | Sign in through Chrome (SPID/CIE) or import a cookie; check or drop the session |
| `slots NRE` | First free slot of every facility, with area, date and waiting-target filters |
| `watch NRE` | Poll `slots` every few minutes until one matches; NDJSON events, notification, `--exec`, `--log` |
| `info priorities` / `channels` / `rights` / `deadline` | Priority classes, where to turn, the guarantee path, the latest date for a class |
| `delegations list`, `recipes list` | *Experimental.* The people you can act for, the prescriptions CUPWeb offers |
| `bookings list` / `history`, `waitlists list` | *Experimental.* Booked and past appointments, official waiting lists |
| `mcp` | Run as an MCP server |
| `doctor`, `schema`, `config show` / `init` | Setup check, command introspection for agents, configuration |

Global options (`-f`, `--fields`, `--debug`) go **before** the command. `sanita-er schema` prints the
exact options of every command.

### Experimental commands

`delegations`, `recipes`, `bookings` and `waitlists` read pages that follow the patterns documented in
the public pages and are tested on anonymised synthetic pages, but they
have not been checked against a signed-in account yet. If one returns nothing or looks wrong, run it
with `--save-html FILE`, **remove the personal data**, and open an issue. `slots` and `watch` are
based on a real page captured from a signed-in session.

## Output and exit codes

stdout carries data only: JSON when it is not a terminal, a table on a terminal. Errors are one JSON
object on stderr with `exitCode`, `reason`, `message` and, usually, a `hint`.

| Code | Meaning |
|---|---|
| 0 | Ok (for `watch`: a slot matched) |
| 1 | CUPWeb or network error |
| 2 | Setup needed: no session, or it expired. Run `sanita-er auth login` |
| 3 | Invalid input (NRE, province, date, duration, profile) |
| 4 | Blocked by a safety rule (for example an interval below five minutes) |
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
```

Environment variables override it: `SANITA_ER_FORMAT`, `SANITA_ER_PROVINCES`, `SANITA_ER_NOTIFY`,
`SANITA_ER_CHROME`, `SANITA_ER_CONFIG_DIR`, `SANITA_ER_STATE_DIR`.

## MCP server

The same commands are available as an [MCP](https://modelcontextprotocol.io/) server, for Claude Code, Claude Desktop, OpenAI Codex, Google Antigravity, Gemini CLI, Cursor and other clients:

```bash
pipx install --force "sanita-er-cli[browser,mcp] @ git+https://github.com/lore2601/sanita-er-cli"
claude mcp add --scope user sanita-er -- sanita-er mcp      # Claude Code
codex mcp add sanita-er -- sanita-er mcp                    # OpenAI Codex
```

Every tool is read-only. Signing in and `watch` stay on the command line.

To use it from claude.ai, ChatGPT or another computer, `sanita-er mcp --http` runs on a server, with authentication. It never uses credentials stored there: only public information is served, no health data.

## Privacy and safety

- Everything is local. There is no telemetry and nothing is sent anywhere but `cupweb.it`.
- Prescriptions, appointments and waiting lists are health data. Treat saved pages (`--save-html`)
  and the `--log` file accordingly.
- Polling is slow on purpose: CUPWeb serves a whole region. Use `watch`, not a tight loop.
- Your use of CUPWeb is subject to its terms; automating your own account in read-only mode is your
  responsibility.

## Limits

- **Phone-only services.** Many services, especially follow-up visits, are not bookable online at all.
  `slots` tells you; a watcher cannot change that.
- **Sessions end.** Regular polling should keep CUPWeb's idle timeout from firing, but this has not
  been measured over days and the absolute limit is not documented. Signing in with SPID or CIE
  cannot be automated: when the session ends, `watch` stops with exit code 2 and you sign in again.
- **One authority at a time.** The list is the one CUPWeb shows for your authority (for example AUSL
  Romagna). Changing authority is not supported yet.
- **Page-based.** There is no public API: a change in the portal can break a command.

## License

[Apache-2.0](LICENSE)
