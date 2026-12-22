# Owner-reviewed Threads posts

Off by default. Set `RICH_MEDIA_ENABLED=1` on the existing Telegram admin process only when ready. Use `DRY_RUN=1` first: approvals still exercise the quality gate and quotas but never contact Threads, reserve a slot or create a post row. No scheduler or extra service is required. The worker inherits both settings. Disable with `RICH_MEDIA_ENABLED=0`.

Use an authorized private Telegram chat (`TG_ADMIN_IDS` or `TG_CHAT_ID`) and the exact configured account with an existing database. Send **one** command, replacing the examples with your own content:

```text
/rich @example {"text":"A spring morning","items":[{"type":"video","url":"https://media.example.org/spring.mp4","alt_text":"A river at sunrise"}]}
/rich @example {"text":"Before and after","items":[{"type":"image","url":"https://media.example.org/before.jpg","alt_text":"The empty room"},{"type":"video","url":"https://media.example.org/after.mp4","alt_text":"The finished room"}]}
/rich @example {"text":"My reaction","gif_id":"abc123"}
/rich @example {"text":"Field notes","attachment":"The longer text goes here"}
```

For long content send the JSON alone as a UTF-8 document (≤100,000 bytes), caption `/rich @example`. Text is limited to 500 characters; avoid a trailing full stop on the caption, since changes during normal cleanup invalidate approval. Supply exactly one format: 1–20 ordered images/videos (optional `alt_text` ≤1,000 characters each), a GIPHY ID, or a plain text attachment ≤10,000 characters. Use stable, public HTTPS media URLs without credentials, ideally immutable versioned assets. The preview binds the URLs, not the bytes at the host. Review the media separately. The bot doesn't upload, convert, search for, or download those files.

Check the account and full JSON preview, then send the exact `/rich_approve …` shown by the bot. Only that private sender may confirm. The key is single-use, expires after 10 minutes, and is replaced by the next preview or cleared by restart. Ignore it to cancel. A busy account rejects another approval. An account-specific worker calls `bot.publish` and checks the live username before creating any container. Rich posts count against normal post limits and spacing; visuals also use the daily visual slot. Successful `posts.kind` values: `rich:image`, `rich:video`, `rich:carousel`, `rich:gif`, `rich:attachment`.

Threads must support the requested format and be able to fetch every item. The bot waits for processing, never strips rejected attachments or quote references, and makes one final publish attempt. If the outcome is unclear, **check Threads before starting over**: an ambiguous final request retains its reservations. No automatic resend or switch to a plain post. API support was tested with fixtures, not a live account.
