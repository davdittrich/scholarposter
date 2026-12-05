# Changelog

## Unreleased

### Migration

*   **Log file location.** `[logging] file` now resolves against the config directory, not the working directory. Existing crontabs that redirect cron output to `<config dir>/scholarposter.log` must redirect to `scholarposter.cron.log` instead, or the cron output and the log share one file. Edit the crontab by hand (`crontab -e`); `install.sh` only fixes new installs. See "Migrating an existing crontab" in the README.
*   **`agy` timeout.** `[agy] timeout_seconds` now applies to each `agy` call, not to a whole summary.

### Changed

*   The summarizer reads the whole document: it splits long texts into chunks, summarizes each chunk and reduces the results. The 50,000-byte input cut and the 20-page PDF limit are gone. The HTML cap is 50 MB and the PDF download cap is 500 MB. `extractive` still reads at most 1 MB.
*   `agy` receives its prompt and text on stdin as stream-json, so the text no longer shows in the process list, and token counts are real.
*   A summary over `max_chars` ends at a word boundary with `…`.
*   A backend that is down (connection error, missing CLI, or a timeout on a single call) is skipped for the rest of a run.
*   Web pages keep their headings: the page text is Markdown.
