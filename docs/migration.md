# Upgrading from the earlier install

This guide takes an existing scholarposter install to the current version. Do the steps in order. Steps 1 to 4 need your action. Step 5 lists behaviour changes that need none, and step 6 shows how to check the result.

Paths below assume the install directory `~/scholarposter` and the source checkout `~/scholarposter-src`. Replace them with yours.

## 1. Re-run the installer

The new version replaces `tomli_w` with `tomlkit`, so the virtualenv needs the new dependency.

```bash
cd ~/scholarposter-src
git pull
./install.sh ~/scholarposter
```

The script reuses the virtualenv and never overwrites `config.toml` or `.env`. Two changes apply to you:

- `install.sh` no longer edits your shell rc file. If `~/.local/bin` is not on your `PATH`, it prints the line to add. Add it yourself.
- `install.sh` refuses a destination that equals, contains, or lies inside the source directory. Before, such a destination could delete the source when `rsync` was missing.

## 2. Change the cron log file

`[logging] file` now resolves against the config directory, so the program writes its own log to `~/scholarposter/scholarposter.log` (default name). Before, a relative path landed in the directory cron ran from, usually `$HOME`.

An old crontab redirects cron output to the same name. Two writers on one file break log rotation. Move the redirect to `scholarposter.cron.log`. `install.sh` does not touch an existing crontab, so edit it by hand.

```bash
crontab -l > ~/crontab.bak     # keep a copy
crontab -e
```

Before:

```
*/30 * * * * /home/user/scholarposter/.venv/bin/scholarposter run --config /home/user/scholarposter/config.toml >> /home/user/scholarposter/scholarposter.log 2>&1
```

After:

```
*/30 * * * * /home/user/scholarposter/.venv/bin/scholarposter run --config /home/user/scholarposter/config.toml >> /home/user/scholarposter/scholarposter.cron.log 2>&1
```

An old `scholarposter.log` in your home directory is now unused. You can delete it. An absolute `[logging] file` stays absolute.

## 3. Delete the old audit lock

`sync-engagement` used to lock `audit.lock` next to the audit file. It now uses `scholarposter.lock`, like `run`, `retry`, `set-watermark` and `auth linkedin`. Nothing reads `audit.lock` any more.

```bash
rm -f ~/scholarposter/audit.lock
```

If you set a custom `[audit] file`, the old lock was `<file name without extension>.lock` in the same directory.

## 4. Check your config

Existing config files load, except those with the keys in the last row. Look at these keys:

| Key | What changed | What to do |
|-----|--------------|------------|
| `[discovery] enabled` | Removed. Nothing read it, and `discover` ran without it. | Delete the line. An old line is ignored. |
| `[discovery] limit` | A value above 100 loads as 100 and logs a warning. | Set a value from 1 to 100. |
| `[discovery] modes` | `["all"]` runs all three modes. An unknown name makes `discover` exit 2. `run` still loads the config. | Fix typos. |
| `audit.min_report_sample`, `discovery.sources` | Removed. They did nothing. | Delete the lines. They are ignored. |
| `[enrichment.summarization] backend`, `[enrichment.summarization.gemini]` | Both are config errors. Most commands print `Config error: ...` and exit 1; the exceptions are listed in the linked section. | Rename to `backends` (a list) and `agy`. See [summarization.md](summarization.md#upgrading-from-the-backend-key). |

Run `scholarposter config-update --diff` to see the keys that your file lacks. See [configuration.md](configuration.md) for every key and default.

## 5. Behaviour changes that need no action

Read this list once. Each item names the doc that owns the details.

**State and files**

- `state.json` can hold a `mastodon` entry with one key, `refresh_warning_last_sent`: the date of the last revoked-token notice. `status` does not list it. `refresh_failure_count` in `state.json` did nothing and is gone. An old entry is harmless.
- A corrupt `bibliography.json` (invalid JSON, or not a list) is moved to `bibliography.json.bak`. `bibliography` and `discover` then exit 1 and name the path. `run` and `retry` log `Bibliography not updated` and continue. The original file is gone after the move, so the next command starts an empty bibliography. To recover, repair the `.bak` file (a JSON list), then rename it to `bibliography.json`. If a `.bak` file already exists, the move does not happen: the bad file stays in place, and those commands keep failing until you fix or remove one of the two files.
- `auth mastodon` keeps the comments and blank lines of `config.toml` and changes only the `[mastodon]` keys.
- `auth linkedin` and `auth mastodon` print one `Error: ...` line and exit 2 on any unexpected error. With a busy lock, `auth linkedin` says that the token is saved but the state still reads `auth_expired`. See [auth-linkedin.md](auth-linkedin.md).

**Posting**

- The last-processed toot ID moves only after a real outcome, and never backwards. See [commands.md](commands.md#run).
- `run --dry-run` and `retry --dry-run` write no durable state, prune nothing, and send no alert or failure notice. They still append one audit line with status `dry_run` (when audit is on), fill the enrichment cache, create the lock file, and log in to Bluesky. They write no log file. See [commands.md](commands.md#run).
- Bluesky retries only after a connect error or an HTTP 429 before the first chunk exists. Any other failure is final for that run. To post the toot again, run `scholarposter retry --platform bluesky --toot-id <id>`. A thread that fails midway is rolled back and not repeated by the next `run`.
- LinkedIn: an HTTP 401 gives a skipped result with `auth_expired`. Later runs skip LinkedIn until you run `scholarposter auth linkedin`. Only HTTP 429 and connect errors retry.
- A revoked Mastodon token (HTTP 401) sends one notice a day, under the `mastodon` key of `state.json`. Before, a notice went out on every run, labelled `linkedin`.
- `run` sends no second failure notice for the same error on the same toot. `retry` sends no failure notice.
- The token-expiry and revoked-token notices go to the notification backends of the file named by `--config`. Before, they used `config.toml` in the config directory.

**Summaries**

- `[enrichment.summarization.agy] timeout_seconds` applies to each `agy` call, not to a whole summary.
- The summarizer reads the whole document. It splits long text into chunks, summarizes each chunk, and reduces the results. The 50,000-byte input cut and the 20-page PDF limit are gone. The HTML download cap is 50 MB and the PDF cap is 500 MB. The `extractive` backend reads at most 1 MB. See [summarization.md](summarization.md).
- Lemonade requests now send `enable_thinking: false` (new setting `think_off`, default `true`), so a reasoning model skips its thinking tokens. A model that rejects the field makes the call fail with a WARNING: set `think_off = false` in `[enrichment.summarization.lemonade]`. `scholarposter config-update` adds the key to an old config.
- Lemonade and Ollama calls repeat the summary prompt after the text, and every LLM backend gets an instruction appended to your prompt. It asks for five versions of the summary, from the most detailed to the shortest, and the code picks the longest one of at most `max_chars` characters (a summary is cut with `…` only when none fits). Think blocks in a model reply are removed, also in the chunk summaries of a long text. Each call has room for `ctx_size - 2 * prompt_bytes` bytes of text. A custom `prompt` needs no edit. See [summarization.md](summarization.md).
- A timeout in a multi-chunk run logs one WARNING (`Summarizer: <backend> failed: ReadTimeout`) before the next backend runs. Before, it logged nothing.

**Filters**

- `skip_hashtags` and `require_hashtags` accept a leading `#`, like `hashtag_rules`. See [filtering.md](filtering.md).

**Discovery**

- `discover` always runs when you call it. Without `--limit`, it uses `discovery.limit` (it capped at 10 before).
- An unknown `--mode` exits 2 and names the value. It exited 1 before.
- `discover --json` with `--email-digest` or `digest_auto` sends the digest. The status lines go to stderr, so stdout stays JSON.

## 6. Check that the upgrade worked

Run these from `~/scholarposter` (or pass `--config`). The outputs below come from a test run on the current code.

The new dependency is installed:

```bash
~/scholarposter/.venv/bin/python -c "import tomlkit; print(tomlkit.__version__)"
```

```
0.15.3
```

Your version can differ. Any version from 0.13 on is fine.

The command list is the current one. It shows 11 commands and the `auth` group:

```bash
scholarposter --help
```

An old config that sets `enabled = true` and `limit = 500` under `[discovery]` loads, and the limit becomes 100:

```bash
scholarposter config validate --config config.toml
```

```
2026-12-05 14:41:07.448 +01:00 | WARNING  | scholarposter.config:_clamp_limit:238 - Config: discovery.limit = 500 is above 100 (OpenAlex page size); using 100
...
  limit: 100
```

The time stamp and the `:_clamp_limit:238` position vary. The text after the dash stays the same.

An unknown discovery mode exits 2 before any network call:

```bash
scholarposter discover --mode bogus; echo "exit=$?"
```

```
Unknown mode 'bogus' in --mode. Choose from: all, cited-by, cites, co-cited.
exit=2
```

Last, check these by eye:

```bash
crontab -l | grep scholarposter    # the redirect ends in scholarposter.cron.log
ls ~/scholarposter/audit.lock      # must report: No such file or directory
scholarposter run --dry-run        # no error; no change in state.json
```
