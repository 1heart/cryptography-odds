# Cryptography breakthrough odds

`odds.html` is a self-contained page. `update.py` refreshes it with the latest prices from
Manifold, Kalshi, Polymarket and Futuur, rewriting the embedded data and writing `data.json`.
When the page is served over http(s), an open tab re-fetches `data.json` every 5 minutes
(and when the tab regains focus) and redraws in place, keeping the reader's chart selection.

## Run locally

```sh
python3 update.py --loop 300          # refresh every 5 minutes
python3 -m http.server 8000           # in another terminal; open http://localhost:8000/odds.html
```

## Host it

- **GitHub Pages:** push this folder to a repo and set Settings → Pages → Source to
  "GitHub Actions". `.github/workflows/update.yml` refreshes and redeploys every 15 minutes.
- **Any static host or server:** run `python3 update.py` from cron and serve `odds.html` and
  `data.json` from the same directory.

## Severity ladder

`markets.json` defines the levels (0–8) and every market shown on the Severity ladder,
The Dec 2 finding and Response tabs: its venue reference, level, badges and notes.
Supported kinds: `pm` (Polymarket event slug), `kx` (Kalshi event ticker), `mf` (Manifold
binary slug), `mf-multi` (Manifold multiple-choice slug), `series` (a contract already in the
chart data) and `static` (venues without a usable API). Adding an entry is enough: the next
`update.py` run fetches it, renders its row and starts charting every contract in it.

Badges: cost (`theory`, `practical` — feasibility shown, `demo` — executed break, `signal`, `policy`), mechanism (`classical`, `quantum`,
`either`) and `confirm` (`official` or `private`), taken from each market's resolution rules.

A source that fails keeps its previous data and is reported as a warning; the run fails only
when nothing at all could be refreshed, so one flaky venue never blocks a deploy.

## What doesn't update

Metaculus, OPINION and Predict.fun figures are December 2 snapshots (no usable public API),
as is the written commentary on the Compare venues and Unpriced scenarios tabs.

`odds.snapshot-2026-12-02.html` is the original, unmodified page.
