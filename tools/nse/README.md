# NSE Index OI Dashboard

Evening end-of-day open-interest dashboard for Nifty, Bank Nifty, Fin Nifty and Midcap Select,
built from the NSE F&O bhavcopy (via jugaad-data) on GitHub Actions. No laptop or login needed.

- Page: https://dexterslabai.github.io/fno-reports/oi/
- Schedule: Mon-Fri 19:17 IST, retry 21:59 IST (`.github/workflows/nse-oi.yml`)
- Data: `data/nse/summary.csv` (daily metrics per index), `data/nse/bhav/*.csv.gz`
  (daily snapshot: futures + nearest 3 option expiries, strikes within 12% of spot)
- First run backfills 365 days; later runs fill any missed days automatically.

Telegram (optional): add repository secrets `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.

Manual run: Actions tab -> NSE OI dashboard -> Run workflow.
Only the archive (bhavcopy) endpoints are used; NSE's live API blocks GitHub's servers.
Educational only, not investment advice.
