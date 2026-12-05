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

## What updates and what doesn't

Live: the price-history chart, the June 2027 Manifold scenarios, Polymarket deadline strips,
Kalshi and Polymarket comparisons, related Manifold markets, and Futuur prices.

Static (no usable public API): Metaculus, OPINION and Predict.fun figures, plus all written
commentary and evidence notes, which date from December 2, 2026.

To track another contract, add an entry to the JSON in `#co-history-data` inside `odds.html`
with a `ledger` URL of the same form as its neighbours, then run `update.py`.
`odds.snapshot-2026-12-02.html` is the original, unmodified page.
