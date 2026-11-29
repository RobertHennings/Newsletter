# E-mail: HTML body, inline charts, sending

## The three artefacts

| File | Images | Best for |
|---|---|---|
| `.html` | embedded as base64 data URIs (single file, about 2 MB) | browser, Apple Mail, Thunderbird, copy-paste into Outlook desktop |
| `.eml` | inline MIME parts referenced as `cid:` (HTML body about 80 KB) + PDF attached | double-click to open as a ready message in Outlook / Apple Mail / Thunderbird; most robust for real delivery |
| in memory (`ReportFiles.html_cid`, `.images`) | cid references + `{cid: PNG bytes}` | what `send_newsletter()` hands to your client |

Why two image modes: Gmail (web) and Outlook.com do not display data-URI images; inline cid parts work in all major clients.
Charts are downscaled to 1100 px width before embedding.

## What the HTML contains

Header band with title and calendar week, contents with anchor links, every enabled section (headings, KPI tiles, tables,
charts, bullets, source notes) and the disclaimer. It is a single 700 px centred column built from tables with a small
`<style>` block; this renders in Gmail, Apple Mail, Outlook desktop (Word engine) and mobile clients. A preheader text (inbox preview)
is included. Tables longer than `HTML_MAX_TABLE_ROWS` are cut with a note "n more rows in the attached PDF". On top of that the build shrinks long tables stepwise (`HTML_ROW_STEPS`) until the HTML is below `HTML_MAX_KB` (98 KB), so Gmail does not clip the message even when more sections are switched on.

Outlook desktop notes: it ignores `max-width` (the table has a fixed width attribute instead) and does not support rounded corners;
the design uses neither. Dark-mode clients may invert colours; charts have a white background so they stay readable.

## Sending

`send_newsletter(files, win)` in `Newsletter.py` tries, in this order:

1. **Your own client.** If a module `email_client` with `send_email` can be imported it is called as

   ```python
   send_email(to=[...], subject="...", body="plain text", html="<html>... cid:chart01@newsletter ...",
              inline_images={"chart01@newsletter": b"<png bytes>", ...}, attachments=["/path/to.pdf"])
   ```
   Adapt the keyword names in `send_newsletter()` to your client's real signature. If your client only accepts a finished
   MIME message use `util.build_email_message(html, images, subject, sender, recipients, attachments)`, which returns an
   `email.message.EmailMessage`. If it only accepts an HTML string without inline images use the data-URI file
   (`files.html.read_text()`), accepting the Gmail limitation, or host the charts and use absolute `https://` image URLs.
2. **Built-in SMTP.** If `config.SMTP_HOST` is set: STARTTLS login with `SMTP_USER` and the password from the environment variable `SMTP_PASSWORD_ENV`.
3. Otherwise a clear error; open the `.eml` draft manually.

Relevant `config.py` settings: `SEND_EMAIL`, `EMAIL_RECIPIENTS`, `EMAIL_SUBJECT` (`{week}`, `{year}` placeholders), `EMAIL_SENDER`,
`EMAIL_ATTACH_PDF`, `EMAIL_BODY_WIDTH_PX`, `HTML_MAX_TABLE_ROWS`, `HTML_MAX_KB`, `HTML_ROW_STEPS`, `SMTP_*`.

## Testing safely

1. Build without sending: `python Newsletter.py`, open the `.eml` and send it to yourself.
2. Send a test to your own address: `EMAIL_RECIPIENTS = ["me@example.com"]`, `python Newsletter.py --send`.
3. Check one Gmail and one Outlook inbox plus a phone before widening the recipient list.
4. Keep `SEND_EMAIL = False` while developing so a normal run never mails anybody.

## Changing the e-mail look

All look-and-feel is in `styling.py`: `HTML_CSS` (table styles), `html_report()` (header, contents, footer) and the `_html` twin of
each helper. Colours come from `config.py`. Keep inline styles or the `HTML_CSS` classes simple; avoid flexbox, grid, web fonts and
JavaScript, which most e-mail clients ignore.
