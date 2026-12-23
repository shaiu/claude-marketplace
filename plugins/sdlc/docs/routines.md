# The software factory's routines

How to run sdlc unattended with Claude Code routines (the cloud "scheduled tasks" in claude.ai): which routines to make, the exact setup of each, what must be in place first, the limits, and the fallback that runs the same loop on your own server.

The loop: a ticket reaches `Ready` (you set it, or sync does once a `Refined` ticket's dependencies are all `Done`); the **implement** routine works it to a pull request; the **review** routine comments on that pull request; you merge; the **sync** routine marks the ticket `Done` and unblocks what depends on it. Your gates are refining a ticket and merging its pull request.

Every routine's prompt is a single command. All the logic stays in this plugin, so a routine never needs editing when sdlc changes, only a re-upload of the plugin.

## Which routines, and how many

Make **one implement routine and one review routine per repository** the factory works in, and **one sync routine** in all. For two repositories, `owner/app` and `owner/lib`, that is five routines.

Why one per repository: the scripts work in the checkout they run in (`implement.py pick` picks only tickets whose `Repo` is that checkout's), and a pull request event starts the run at the pull request's head commit only in the routine's **first** repository. A second repository in the same routine would be checked out at its default branch instead.

## Implement

| Setting | Value |
|---|---|
| Prompt | `/sdlc:implement --factory` |
| Trigger | Schedule: hourly |
| Repositories | The one repository this routine works in, and no other |
| Connectors | Notion and GitHub only |

Each run picks at most one ticket: `Ready`, a `Task` owned by `Agent`, in this repository, every dependency `Done`, lowest `Order` first. It claims it (`In progress` and a dated token in `Run`), works it, opens the pull request on `epic-<n>/<key>` and sets `In review` (or `Held`, with a draft pull request, when the ticket has a `Hold until`). On any stop it sets the ticket back to `Refined`, never `Ready`, and leaves one comment saying why. Nothing eligible, or the daily run cap reached, means it changes nothing.

## Review

| Setting | Value |
|---|---|
| Prompt | `/sdlc:review` |
| Trigger | GitHub event `pull_request.opened`, with the filters: head branch starts with `epic-`, base branch equals `main` |
| Repositories | The repository the trigger watches, **first** |
| Connectors | Notion and GitHub only |

With no pull request named, the review takes the open pull request whose head is the checked-out commit. It finds the ticket from the branch `epic-<n>/<key>`, reviews the diff against the ticket's brief, and keeps one comment on the pull request with ranked findings. It never approves, requests changes or merges, and writes nothing to Notion. A branch that matches no ticket gets no comment.

## Sync

| Setting | Value |
|---|---|
| Prompt | `/sdlc:sync` |
| Triggers | GitHub event `pull_request.closed`, filtered to merged pull requests, one trigger per repository; and a daily schedule |
| Repositories | One repository whose `.claude/sdlc.json` lists every repository the factory works in |
| Connectors | Notion and GitHub only |

Sync with no epic named brings every open epic up to date from GitHub: merged tickets become `Done`, and a `Refined` ticket whose dependencies are now all `Done` becomes `Ready`. The daily schedule catches a webhook GitHub dropped; running sync twice changes nothing the second time.

## Before the first run

1. **The plugin reaches the run.** A cloud run does not add a marketplace a repository lists in its settings, so sync sdlc to your claude.ai account, and upload it again on every sdlc release: a routine runs the version on the account, not the one in the repository.
2. **Each repository has its config.** `.claude/sdlc.json`, committed on the default branch, with `dailyRunCap` set to the same value in every repository (see [the README](../README.md#configure)).
3. **The tickets database has a `Run` text property.** The implement routine writes its claim there.
4. **`main` is protected in every repository a routine pushes to,** by a ruleset no one can bypass, admins included. A run pushes with your connected GitHub access, so branch protection your own access can bypass does not stop it. This repository's ruleset is `.github/rulesets/main.json`, applied with `scripts/ruleset.sh`.
5. **The Claude GitHub App is installed** on every repository a review or sync trigger watches; GitHub triggers need it.

## Limits

- **Daily run cap.** At most `dailyRunCap` claims (default 3) per UTC day, counted across every repository from the dated tokens in `Run`. A run that stopped after its claim still counts.
- **Empty runs still start.** An hourly implement routine starts a session every hour, even when nothing is eligible or the cap is reached; it stops at once, but it is still a run.
- **Webhook caps.** GitHub events past the routine's and the account's hourly caps are dropped. The daily sync catches up; a dropped review is not retried.
- **No GraphQL in cloud runs.** Claude Code cloud sessions refuse GitHub's GraphQL API, and with it every `gh pr` command. Since sdlc 0.6.1 every script reaches GitHub through `gh api` REST routes, and a test keeps it that way.
- **Research preview.** Routines' behaviour and limits may change.
- **Usage.** Runs draw on the same subscription usage pool as your interactive sessions.

## VPS fallback

If routines stop fitting, run the same loop from your own server. Only the runner changes: the contract (a Notion ticket, its `epic-<n>/<key>` branch and one pull request) and every skill stay the same.

- **Dispatcher.** A small TypeScript service on the VPS, on a timer and on GitHub webhooks. It reads the tickets database through the Notion API with an integration token shared only with Company HQ, and starts work only when a ticket is eligible, so empty runs cost nothing.
- **Implement and review.** For each repository it keeps a checkout and runs `claude -p "/sdlc:implement --factory"` there, and `claude -p "/sdlc:review <PR>"` for an opened pull request on an `epic-` branch. Install the plugin in each checkout as the README says, and give Claude Code a Notion connection there.
- **Sync.** Keep the sync routine, or run `claude -p "/sdlc:sync"` from the dispatcher after a merge and once a day.
- **Cost.** `claude -p` draws on the Agent SDK credit, not the subscription pool the routines use.
- **Push protection.** The rulesets on `main` hold for the VPS's GitHub access too.
