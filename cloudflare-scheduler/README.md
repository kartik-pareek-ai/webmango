# Daily video schedule fallback

GitHub Actions remains the primary trigger at 07:00 IST. This Cloudflare Worker
checks GitHub every five minutes during the 07:00 IST hour, starting at 07:05.
If today's `Daily video` run is missing or failed, it dispatches the existing
workflow in `catchup` mode. It stops after three runs for the day.

The workflow's concurrency group and `last_upload_day` state guard prevent the
fallback from uploading twice if GitHub's own schedule starts late.

## Cost and permissions

The Worker uses one Cron Trigger and only a few GitHub API requests each day,
which fits within [Cloudflare Workers Free limits](https://developers.cloudflare.com/workers/platform/pricing/).
GitHub Actions usage is unchanged. This adds an independent fallback but
cannot guarantee either provider will never have an outage.

Create a **fine-grained personal access token** on GitHub:

1. Open https://github.com/settings/personal-access-tokens/new.
2. Select `kartik-pareek-ai` as the resource owner.
3. Choose access to only the `webmango` repository.
4. Grant `Actions` repository permission `Read and write`; no `Contents`
   permission is needed.
5. Set an expiry and generate the token. GitHub shows it only once.

Never paste the token into chat or commit it to the repository.
GitHub requires the `Actions: write` permission to dispatch a workflow; the
Worker also reads today's run state to avoid duplicate dispatches.

## Deploy

1. Install Node.js/npm if needed, then create a free Cloudflare account.
2. From this directory, run `npx wrangler login`.
3. Deploy the Worker with `npx wrangler deploy`.
4. Immediately add the token as a Cloudflare secret:
   `npx wrangler secret put GITHUB_TOKEN`
   Paste the token into the hidden prompt, not into a command or source file.
5. In Cloudflare, open **Workers & Pages → webmango-daily-dispatch → Triggers**
   and confirm the Cron Trigger is `*/5 1 * * *` (UTC). Cloudflare invokes it
   from 06:30–07:25 IST; the code only checks for runs and acts from
   07:05–07:25 IST.
6. Use **Logs** for dispatch errors and confirm the GitHub Actions run appears.

The Worker queries today's workflow runs before dispatching. An active or
successful run suppresses a duplicate; failed runs can be retried up to the
three-run daily cap. For the API permission details, see [GitHub's workflow
dispatch documentation](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event).
