#!/usr/bin/env python3
"""Refresh odds.html (and data.json) with the latest prices from each market.

Usage:
  python3 update.py              # update once
  python3 update.py --loop 300   # keep updating every 300 seconds

The series list lives in odds.html itself (the JSON in #co-history-data):
each entry's `ledger` URL says where its history comes from. To add a
contract, add an entry there with the same shape and run this script.
Standard library only. If one venue fails, its previous data is kept.
"""
import argparse, html, json, os, re, ssl, sys, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = os.path.join(HERE, 'odds.html')
DATA = os.path.join(HERE, 'data.json')
PACIFIC = ZoneInfo('America/Los_Angeles')
UA = 'Mozilla/5.0 (compatible; crypto-odds-updater/1.0)'

# Contracts shown side by side on "Compare venues": Kalshi ticker -> Polymarket series id.
COMPARE = {
    'KXRSA2048-RSAB-28JAN01': 'poly-7468166',
    'KXRSA1024-RSAB-28JAN01': 'poly-7477575',
    'KXFACTORP-35-28JAN01': 'poly-7492403',
}
KALSHI_EVENTS = ['KXRSA2048-RSAB', 'KXRSA1024-RSAB', 'KXFACTORP-35', 'KXQUANTUM']
# Polymarket deadline strips on "Other deadlines": volume key -> series ids.
POLY_GROUPS = {
    'rsa2048': ['poly-7468164', 'poly-7468165', 'poly-7468166', 'poly-7475983'],
    'rsa1024': ['poly-7477571', 'poly-7477573', 'poly-7477575', 'poly-7477577'],
    'btc': ['poly-1912458', 'poly-1912459'],
    'cirg': ['poly-7487455', 'poly-7487456', 'poly-7487457'],
    'factoring': ['poly-7492401', 'poly-7492402', 'poly-7492403'],
}
POLY_BOOK_NOTES = ['poly-7492403']
MANIFOLD_JUNE_2027 = '952qpynq65'

_ctx = ssl.create_default_context()
if os.path.exists('/etc/ssl/cert.pem'):  # python.org builds on macOS ship without a CA bundle
    _ctx.load_verify_locations('/etc/ssl/cert.pem')


def get(url, tries=3):
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'application/json'})
            with urllib.request.urlopen(req, timeout=30, context=_ctx) as r:
                return json.load(r)
        except Exception:
            if attempt == tries - 1:
                raise
            time.sleep(1.5 * (attempt + 1))


def iso_ts(z):
    if not z:
        return None
    dt = datetime.fromisoformat(z.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def compress(points):
    """Sort, keep the last price per second, and drop repeats of the previous price."""
    out = []
    for t, p in sorted(points, key=lambda x: x[0]):
        p = round(p, 7)
        if out and out[-1][0] == t:
            out[-1][1] = p
            if len(out) > 1 and out[-2][1] == p:
                out.pop()
        elif not out or out[-1][1] != p:
            out.append([t, p])
    return out


def qs(url):
    return dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))


# ---------------- formatting ----------------

def num(v, places=1):
    s = f'{v:.{places}f}'
    if '.' in s:
        s = s.rstrip('0').rstrip('.')
    return s if s != '-0' else '0'


def show_pct(p):
    """Displayed percentage in the style the page uses: <1%, 1.9%, 15%."""
    if p is None:
        return '—'
    if 0 < p < 1:
        return '<1%'
    return (num(p, 1) if p < 10 else num(p, 0)) + '%'


def cents(d):
    return num(float(d) * 100, 1) + '¢'


def mana(v):
    return 'Ṁ' + (f'{v:,.0f}' if v >= 1000 else num(v, 2))


def pacific(ts, date=True):
    dt = datetime.fromtimestamp(ts, PACIFIC)
    clock = dt.strftime('%-I:%M ') + ('a.m.' if dt.hour < 12 else 'p.m.')
    if not date:
        return f'{clock} Pacific'
    return f'{dt.strftime("%B %-d, %Y")} · {clock} Pacific'


def pacific_short(ts):
    dt = datetime.fromtimestamp(ts, PACIFIC)
    clock = dt.strftime('%-I:%M ') + ('a.m.' if dt.hour < 12 else 'p.m.')
    return f'{dt.strftime("%b %-d")} at {clock} Pacific'


def deadline_phrase(subtitle):
    m = re.fullmatch(r'Before (\d{4})', subtitle or '')
    if m:
        return f'by end {int(m.group(1)) - 1}'
    rest = (subtitle or '').replace('Before ', '').strip()
    try:  # "Before Jul 1, 2027" -> "by June 30, 2027"
        last = datetime.strptime(rest, '%b %d, %Y').date() - timedelta(days=1)
        return f'by end {last.year}' if (last.month, last.day) == (12, 31) else f'by {last.strftime("%B %-d, %Y")}'
    except ValueError:
        return 'by ' + rest


# ---------------- venues ----------------

class Manifold:
    def __init__(self):
        self.markets, self.bets = {}, {}

    def market(self, cid):
        if cid not in self.markets:
            self.markets[cid] = get(f'https://api.manifold.markets/v0/market/{cid}')
        return self.markets[cid]

    def all_bets(self, cid):
        if cid not in self.bets:
            bets, before = [], None
            while True:
                url = f'https://api.manifold.markets/v0/bets?contractId={cid}&limit=1000' + (f'&before={before}' if before else '')
                page = get(url)
                bets += page
                if len(page) < 1000:
                    break
                before = page[-1]['id']
            self.bets[cid] = bets
        return self.bets[cid]

    def series(self, s, now):
        cid = qs(s['ledger'])['contractId']
        answer_id = qs(s['source']).get('answerId')
        m = self.market(cid)
        bets = [b for b in self.all_bets(cid) if not answer_id or b.get('answerId') == answer_id]
        bets.sort(key=lambda b: b['createdTime'])
        target = next((a for a in m.get('answers', []) if a['id'] == answer_id), None) if answer_id else m
        opened = (target.get('createdTime') or m['createdTime']) // 1000
        first = bets[0]['probBefore'] if bets and 'probBefore' in bets[0] else target.get('probability', m.get('probability'))
        pts = [[opened, first * 100]]
        for b in bets:
            if b.get('probAfter') is not None and abs(b['probAfter'] - b.get('probBefore', -1)) > 1e-9:
                pts.append([b['createdTime'] // 1000, b['probAfter'] * 100])
        res, end = target.get('resolution') or m.get('resolution'), None
        if res and (target.get('resolutionTime') or m.get('resolutionTime')):
            end = (target.get('resolutionTime') or m.get('resolutionTime')) // 1000
            final = {'YES': 100, 'NO': 0}.get(res)
            if final is None and m.get('resolutionProbability') is not None:
                final = m['resolutionProbability'] * 100
            if final is not None:
                pts.append([end, final])
        elif m.get('closeTime') and m['closeTime'] // 1000 < now:
            end = m['closeTime'] // 1000
        return dict(points=compress(pts), opened=opened, end=end, resolution=res if res in ('YES', 'NO') else (res or None))


class Kalshi:
    BASE = 'https://api.elections.kalshi.com/trade-api/v2'

    def __init__(self):
        self.markets = {}

    def market(self, ticker):
        if ticker not in self.markets:
            self.markets[ticker] = get(f'{self.BASE}/markets/{ticker}')['market']
        return self.markets[ticker]

    def series(self, s, now):
        ticker = qs(s['ledger'])['ticker']
        trades, cursor = [], ''
        while True:
            page = get(f'{self.BASE}/markets/trades?ticker={ticker}&limit=1000' + (f'&cursor={cursor}' if cursor else ''))
            trades += page.get('trades', [])
            cursor = page.get('cursor')
            if not cursor or not page.get('trades'):
                break
        trades.reverse()  # API is newest first; keep exchange order within a second
        pts = [[iso_ts(t['created_time']), float(t['yes_price_dollars']) * 100] for t in trades]
        m = self.market(ticker)
        end = res = None
        if m.get('status') in ('closed', 'settled', 'finalized', 'determined'):
            end = iso_ts(m.get('settlement_ts')) or iso_ts(m.get('close_time'))
            res = (m.get('result') or '').upper() or None
        return dict(points=compress(pts), opened=iso_ts(m.get('open_time')) or s.get('opened'), end=end, resolution=res)


class Polymarket:
    def __init__(self):
        self.meta = {}

    def market(self, pid):
        if pid not in self.meta:
            self.meta[pid] = get(f'https://gamma-api.polymarket.com/markets/{pid}')
        return self.meta[pid]

    def series(self, s, now):
        token = qs(s['ledger'])['market']
        pts = []
        # Coarse full history plus finer recent samples for the 1D/1W windows.
        for interval, fidelity in (('max', 60), ('1w', 5), ('1d', 1)):
            h = get(f'https://clob.polymarket.com/prices-history?market={token}&interval={interval}&fidelity={fidelity}')
            pts += [[int(x['t']), float(x['p']) * 100] for x in h.get('history', [])]
        m = self.market(s['id'].split('-', 1)[1])
        end = res = None
        if m.get('closed'):
            try:
                end = iso_ts(re.sub(r'\+00$', '+00:00', m['closedTime'].replace(' ', 'T')))
            except Exception:
                end = iso_ts(m.get('endDate'))
            prices = json.loads(m.get('outcomePrices') or '[]')
            if prices and float(prices[0]) in (0.0, 1.0):
                res = 'YES' if float(prices[0]) == 1.0 else 'NO'
        return dict(points=compress(pts), opened=s.get('opened') or (min(p[0] for p in pts) if pts else None), end=end, resolution=res)


class Futuur:
    def series(self, s, now):
        data = get(s['ledger'])
        pts = [[iso_ts(x['x']), float(x['y'])] for x in data[0]['data']] if data else []
        return dict(points=compress(pts), opened=s.get('opened'), end=s.get('end'), resolution=s.get('resolution'))


# ---------------- severity ladder ----------------

MARKETS = os.path.join(HERE, 'markets.json')
SECTION_GROUP = {'finding': 'Dec 2 finding', 'response': 'Response'}
COST = {'theory': 'Theory counts', 'real': 'Real break required', 'signal': 'Indirect signal', 'policy': 'Policy or adoption'}
MECH = {'classical': 'Classical', 'quantum': 'Quantum', 'either': 'Classical or quantum'}
CONFIRM = {'official': 'Official statement counts', 'private': 'Private result counts'}
BASIS = {
    'Manifold': 'Play-money pool probability after each price-changing trade, including the opening pool price and any settlement.',
    'Kalshi': 'Last executed Yes price. A price can persist between trades and differ from the current bid or ask.',
    'Polymarket': 'Sampled Yes price from the exchange: hourly over the full history, every five minutes over the past week and every minute over the past day. Early marks can reflect a wide opening spread.',
}


def parse_date(text):
    for fmt in ('%B %d, %Y', '%b %d, %Y'):
        try:
            return datetime.strptime((text or '').strip(), fmt).date()
        except ValueError:
            pass
    return None


def date_label(d):
    end_of_month = (d + timedelta(days=1)).day == 1
    return d.strftime('%b') + ('' if end_of_month else f' {d.day}') + f' ’{d:%y}'


def kalshi_deadline(m):
    sub = (m.get('yes_sub_title') or '').strip()
    hit = re.fullmatch(r'Before (\d{4})', sub)
    if hit:
        return datetime(int(hit.group(1)) - 1, 12, 31).date()
    d = parse_date(sub.replace('Before ', ''))
    if d:
        return d - timedelta(days=1)
    ct = iso_ts(m.get('close_time'))
    return datetime.fromtimestamp(ct - 6 * 3600, timezone.utc).date() if ct else None


def poly_price(m):
    """(display text, percent, wide spread?) as Polymarket displays a market: the book midpoint."""
    prices = json.loads(m.get('outcomePrices') or '[]')
    if m.get('closed') and prices and float(prices[0]) in (0.0, 1.0):
        return ('YES', 100.0, False) if float(prices[0]) == 1 else ('NO', 0.0, False)
    bid, ask, last = (float(m[k]) if m.get(k) not in (None, '') else None for k in ('bestBid', 'bestAsk', 'lastTradePrice'))
    if prices:
        p = float(prices[0])
    elif bid is not None and ask is not None:
        p = (bid + ask) / 2
    elif last is not None:
        p = last
    else:
        return '—', None, False
    wide = bid is not None and ask is not None and ask - bid > 0.10
    return show_pct(p * 100), p * 100, wide


def short_label(labels, text):
    for prefix, short in (labels or {}).items():
        if text.startswith(prefix):
            return short
    return text if len(text) <= 48 else text[:46].rstrip() + '…'


def entry_group(levels, e):
    if e['section'] == 'ladder':
        lvl = next(l for l in levels if l['id'] == e['level'])
        return f'Level {lvl["id"]} · {lvl["name"]}'
    return SECTION_GROUP[e['section']]


def discover(cfg, venues, series, failures):
    """Fetch each configured market and add chart series for contracts not yet tracked."""
    mf, kx, pm = venues['Manifold'], venues['Kalshi'], venues['Polymarket']
    by_id = {s['id']: s for s in series}
    grouped = set()

    def track(sid, group, spec):
        if sid not in by_id:
            s = {'id': sid, 'opened': None, 'through': None, 'end': None, 'resolution': None, 'points': [],
                 'basis': BASIS.get(spec['venue'], ''), **spec}
            series.append(s)
            by_id[sid] = s
        if sid not in grouped:
            by_id[sid]['group'] = group
            grouped.add(sid)
        return sid

    def one(e):
        group = entry_group(cfg['levels'], e)
        kind, chips, ids = e['kind'], [], []
        model = {**e, 'chips': chips, 'series_ids': ids}
        if kind == 'pm':
            ev = get('https://gamma-api.polymarket.com/events?slug=' + urllib.parse.quote(e['event']))[0]
            model.update(venue='Polymarket', url=f'https://polymarket.com/event/{e["event"]}', meta=f'${float(ev.get("volume") or 0):,.0f} traded')
            for i, m in enumerate(ev.get('markets', [])):
                pm.meta[str(m['id'])] = m
                raw = m.get('groupItemTitle') or m.get('question') or ''
                d = parse_date(raw)
                label = date_label(d) if d else short_label(e.get('labels'), raw)
                text, p, wide = poly_price(m)
                order = d.toordinal() if d else (-(p or 0) if e.get('sortByPrice') else i)
                chips.append({'label': label, 'text': text, 'order': order, 'sub': 'wide spread' if wide else ''})
                tokens = json.loads(m.get('clobTokenIds') or '[]')
                if tokens:
                    ids.append(track(f'poly-{m["id"]}', group, {
                        'venue': 'Polymarket', 'short': f'{e.get("short", e["title"])} · {label}', 'label': f'{e["title"]} · {label}',
                        'source': model['url'],
                        'ledger': f'https://clob.polymarket.com/prices-history?market={tokens[0]}&interval=max&fidelity=60'}))
        elif kind == 'kx':
            ev = get(f'{Kalshi.BASE}/events/{e["event"]}?with_nested_markets=true')['event']
            link = (e.get('links') or [[None, f'https://kalshi.com/markets/{ev["series_ticker"].lower()}']])[0][1]
            vol = 0
            model.update(venue='Kalshi', url=link)
            for m in ev['markets']:
                kx.markets[m['ticker']] = m
                d = kalshi_deadline(m)
                label = date_label(d) if d else m.get('yes_sub_title') or m['ticker']
                v = float(m.get('volume_fp') or 0)
                vol += v
                if m.get('result'):
                    text = m['result'].upper()
                else:
                    bid, ask = float(m.get('yes_bid_dollars') or 0) * 100, float(m.get('yes_ask_dollars') or 0) * 100
                    text = f'{num(bid)}–{num(ask)}%'
                chips.append({'label': label, 'text': text, 'sub': 'no trades' if v == 0 else '', 'order': d.toordinal() if d else 0})
                ids.append(track(m['ticker'], group, {
                    'venue': 'Kalshi', 'short': f'{e.get("short", e["title"])} · {label}', 'label': f'{e["title"]} · {label}', 'source': link,
                    'ledger': f'{Kalshi.BASE}/markets/trades?ticker={m["ticker"]}'}))
            model['meta'] = f'{vol:,.0f} contracts traded · bid–ask shown'
        elif kind in ('mf', 'mf-multi'):
            m = get('https://api.manifold.markets/v0/slug/' + e['slug'])
            mf.markets[m['id']] = m
            n = m.get('uniqueBettorCount', 0)
            model.update(venue='Manifold', url=m['url'], meta=f'{mana(m.get("volume", 0))} play money · {n:,} trader{"s" if n != 1 else ""}')
            ledger = f'https://api.manifold.markets/v0/bets?contractId={m["id"]}&limit=1000'
            if kind == 'mf':
                text = m.get('resolution') if m.get('isResolved') else f'{num(m["probability"] * 100, 1)}%'
                chips.append({'label': e.get('deadline', ''), 'text': text, 'order': 0})
                ids.append(track(f'mf-{e["key"]}', group, {'venue': 'Manifold', 'short': e.get('short', e['title']), 'label': e['title'],
                                                         'source': m['url'], 'ledger': ledger}))
            else:
                answers = sorted(m.get('answers', []), key=lambda a: -a.get('probability', 0))[:e.get('top', 6)]
                for i, a in enumerate(answers):
                    label = short_label(e.get('labels'), a['text'])
                    text = a.get('resolution') or f'{num(a["probability"] * 100, 1)}%'
                    chips.append({'label': label, 'text': text, 'order': i})
                    ids.append(track(f'mf-{e["key"]}-{a["id"]}', group, {'venue': 'Manifold', 'short': label, 'label': f'{e["title"]} · {label}',
                                                                      'source': f'{m["url"]}?answerId={a["id"]}', 'ledger': ledger}))
        elif kind == 'series':
            s = by_id[e['series']]
            ids.append(track(s['id'], group, {}))
            model.update(venue=s['venue'], url=s['source'])
        elif kind == 'static':
            model.update(url=e['url'], meta=e.get('meta', ''))
            chips.extend({'label': l, 'text': t, 'order': i} for i, (l, t) in enumerate(e['chips']))
        chips.sort(key=lambda c: c['order'])
        return model

    models = []
    for e in cfg['markets']:
        try:
            models.append(one(e))
        except Exception as ex:
            failures.append(f'{e["key"]}: {ex}')
            models.append({**e, 'venue': e.get('venue', ''), 'url': e.get('url', ''), 'chips': [], 'series_ids': [],
                           'meta': 'Prices unavailable on the last update.'})
    return models


def finish_series_models(models, venues, by_id):
    """Fill chips for entries that point at an already-tracked series, after the refresh."""
    mf = venues['Manifold']
    for model in models:
        if model['kind'] != 'series' or model['series'] not in by_id:
            continue
        s = by_id[model['series']]
        if s['venue'] == 'Manifold':
            m = mf.market(qs(s['ledger'])['contractId'])
            aid = qs(s['source']).get('answerId')
            if aid:
                a = next(a for a in m['answers'] if a['id'] == aid)
                text = a.get('resolution') or f'{num(a["probability"] * 100, 1)}%'
                meta = f'{mana(a.get("volume", 0))} play money on this outcome · part of a multi-outcome market'
            else:
                text = m.get('resolution') if m.get('isResolved') else f'{num(m["probability"] * 100, 1)}%'
                n = m.get('uniqueBettorCount', 0)
                meta = f'{mana(m.get("volume", 0))} play money · {n:,} trader{"s" if n != 1 else ""}'
        else:
            last = s['points'][-1] if s['points'] else None
            text = f'{num(last[1], 1)}%' if last else '—'
            meta = f'Real money · last price change {datetime.fromtimestamp(last[0], PACIFIC).strftime("%B %-d, %Y")}' if last else ''
        model['chips'] = [{'label': model.get('deadline', ''), 'text': text, 'order': 0}]
        model['meta'] = meta


def esc(t):
    return html.escape(str(t), quote=True)


def badges(m):
    out = []
    if m.get('cost'):
        out.append(f'<span class="badge cost-{m["cost"]}">{COST[m["cost"]]}</span>')
    if m.get('mech'):
        out.append(f'<span class="badge mech-{m["mech"]}">{MECH[m["mech"]]}</span>')
    if m.get('confirm'):
        out.append(f'<span class="badge confirm">{CONFIRM[m["confirm"]]}</span>')
    return f'<div class="mk-badges">{"".join(out)}</div>' if out else ''


def row_html(m):
    def chip(c):
        cls = 'chip chip-done' if c['text'] in ('YES', 'NO') else 'chip'
        sub = '<span class="chip-s">' + esc(c['sub']) + '</span>' if c.get('sub') else ''
        label = '<span class="chip-l">' + esc(c['label']) + '</span>' if c.get('label') else ''
        return f'<span class="{cls}">{label}<strong>{esc(c["text"])}</strong>{sub}</span>'
    chips = ''.join(chip(c) for c in m['chips'])
    more = ''
    if m.get('rules') or m.get('links'):
        links = ''.join(f'<a href="{esc(u)}" target="_blank" rel="noopener">{esc(t)}</a>' for t, u in m.get('links', []))
        more = (f'<details class="mk-more" data-key="{esc(m["key"])}"><summary class="cursor-interaction text-small minor">Settlement rule and sources</summary>'
                + (f'<p class="text-small">{esc(m["rules"])}</p>' if m.get('rules') else '')
                + (f'<div class="sources text-small minor">{links}</div>' if links else '') + '</details>')
    title = f'<a href="{esc(m["url"])}" target="_blank" rel="noopener">{esc(m["title"])}</a>' if m.get('url') else esc(m['title'])
    return (f'<article class="mk"><div class="mk-head"><h4 class="mk-title">{title}</h4><span class="mk-venue text-small">{esc(m.get("venue", ""))}</span></div>'
            f'{badges(m)}<div class="mk-chips">{chips}</div>'
            + (f'<p class="mk-meta text-small minor">{esc(m["meta"])}</p>' if m.get('meta') else '')
            + (f'<p class="mk-note text-small minor">{esc(m["note"])}</p>' if m.get('note') else '')
            + more + '</article>')


def render_sections(cfg, models):
    out = {}
    parts = []
    for lvl in cfg['levels']:
        rows = [row_html(m) for m in models if m['section'] == 'ladder' and m['level'] == lvl['id']]
        body = ''.join(rows) or '<p class="lvl-empty text-small minor">No market prices this level.</p>'
        parts.append(f'<section class="lvl" aria-labelledby="lvl-{lvl["id"]}"><header class="lvl-head"><span class="lvl-id" aria-hidden="true">{lvl["id"]}</span>'
                     f'<div><h3 id="lvl-{lvl["id"]}">Level {lvl["id"]} · {esc(lvl["name"])}</h3><p class="text-small minor">{esc(lvl["desc"])}</p></div></header>'
                     f'<div class="lvl-rows">{body}</div></section>')
    out['ladder'] = ''.join(parts)
    for section in ('finding', 'response'):
        out[section] = '<div class="lvl-rows">' + ''.join(row_html(m) for m in models if m['section'] == section) + '</div>'
    return out


# ---------------- build ----------------

def load_page():
    page = open(PAGE, encoding='utf-8').read()
    m = re.search(r'(<script type="application/json" id="co-history-data">)(.*?)(</script>)', page, re.S)
    return page, m, json.loads(m.group(2))


def build(prev):
    now = int(time.time())
    venues = {'Manifold': Manifold(), 'Kalshi': Kalshi(), 'Polymarket': Polymarket(), 'Futuur': Futuur()}
    failures = []
    cfg = json.load(open(MARKETS, encoding='utf-8'))
    tracked = [dict(s) for s in prev['series']]
    models = discover(cfg, venues, tracked, failures)

    def refresh(s):
        try:
            fresh = venues[s['venue']].series(s, now)
            return {**s, **fresh, 'through': now if not fresh.get('end') else min(now, fresh['end'])}
        except Exception as e:
            failures.append(f"{s['id']}: {e}")
            return s

    with ThreadPoolExecutor(max_workers=6) as pool:
        series = list(pool.map(refresh, tracked))
    if failures and len(failures) == len(series):
        raise SystemExit('every source failed:\n' + '\n'.join(failures))

    by_id = {s['id']: s for s in series}
    live = {'text': dict(prev.get('live', {}).get('text', {})), 'fill': dict(prev.get('live', {}).get('fill', {}))}
    T, F = live['text'], live['fill']

    def safe(label, fn):
        try:
            fn()
        except Exception as e:
            failures.append(f'{label}: {e}')

    T['updated'] = pacific(now)
    T['checked'] = pacific_short(now)
    live['updated_iso'] = datetime.fromtimestamp(now, PACIFIC).isoformat(timespec='seconds')

    mf, kx, pm = venues['Manifold'], venues['Kalshi'], venues['Polymarket']

    def manifold_live():
        m = mf.market(MANIFOLD_JUNE_2027)
        answers = {a['id']: a for a in m['answers']}
        for s in series:
            if s['venue'] != 'Manifold':
                continue
            aid = qs(s['source']).get('answerId')
            if aid and qs(s['ledger'])['contractId'] == MANIFOLD_JUNE_2027:
                a = answers[aid]
                p = a['probability'] * 100
                T[f'm27.{s["id"]}'] = a.get('resolution') or f'{num(p, 1)}%'
                F[f'm27.{s["id"]}'] = round(p, 1)
                T[f'm27.{s["id"]}.vol'] = mana(a.get('volume', 0))
            elif not aid:
                mk = mf.market(qs(s['ledger'])['contractId'])
                T[f'mf.{s["id"]}'] = mk.get('resolution') if mk.get('isResolved') else f'{num(mk["probability"] * 100, 1)}%'
                n = mk.get('uniqueBettorCount', 0)
                T[f'mf.{s["id"]}.stats'] = f'{n:,} lifetime trader{"s" if n != 1 else ""} and {mana(mk.get("volume", 0))} traded.'
        last = m.get('lastBetTime')
        T['m27.note'] = (f'Manifold · Checked {pacific_short(now)}.' + (f' Last trade {pacific_short(last // 1000)}.' if last else '') +
                         f' {m.get("uniqueBettorCount", 0):,} traders and {mana(m.get("volume", 0))} in play money across {len(m["answers"])} outcomes.')
    safe('manifold live', manifold_live)

    def poly_display(pid):
        text, p, _ = poly_price(pm.market(pid.split('-', 1)[1]))
        return text, (round(p, 2) if p is not None else 0)

    def poly_live():
        for gid, ids in POLY_GROUPS.items():
            total = 0
            for pid in ids:
                T[f'pm.{pid}'], F[f'pm.{pid}'] = poly_display(pid)
                total += float(pm.market(pid.split('-', 1)[1]).get('volume') or 0)
            T[f'pmvol.{gid}'] = f'${total:,.0f} traded'
        for pid in POLY_BOOK_NOTES:
            m = pm.market(pid.split('-', 1)[1])
            T[f'pmbook.{pid}'] = f'The year-end 2027 book shows a {cents(m["bestBid"])} bid and a {cents(m["bestAsk"])} ask. The last trade was {cents(m["lastTradePrice"])}.'
    safe('polymarket live', poly_live)

    def kalshi_live():
        for ev in KALSHI_EVENTS:
            e = get(f'{Kalshi.BASE}/events/{ev}?with_nested_markets=true')['event']
            parts = []
            for m in sorted(e['markets'], key=lambda m: m.get('close_time') or ''):
                kx.markets[m['ticker']] = m
                if m['ticker'] in COMPARE:
                    continue
                if m.get('result'):
                    parts.append(f'resolved {m["result"].upper()} {deadline_phrase(m.get("yes_sub_title"))}')
                    continue
                txt = f'{num(float(m["yes_bid_dollars"]) * 100)}–{num(float(m["yes_ask_dollars"]) * 100)}% {deadline_phrase(m.get("yes_sub_title"))}'
                if float(m.get('volume_fp') or 0) == 0:
                    txt += ' (no trades)'
                parts.append(txt)
            T[f'kxe.{ev}'] = ' · '.join(parts) + ('.' if ev == 'KXQUANTUM' else '')
        for ticker, pid in COMPARE.items():
            m = kx.market(ticker)
            T[f'kx.{ticker}.ba'] = f'{num(float(m["yes_bid_dollars"]) * 100)}–{num(float(m["yes_ask_dollars"]) * 100)}%'
            pmk = pm.market(pid.split('-', 1)[1])
            T[f'cmp.{ticker}'] = (f'Kalshi’s last trade was {cents(m["last_price_dollars"])}, with {float(m.get("volume_fp") or 0):,.0f} contracts traded. '
                                  f'Polymarket’s book is {cents(pmk["bestBid"])} bid, {cents(pmk["bestAsk"])} ask, last trade {cents(pmk["lastTradePrice"])}.')
    safe('kalshi live', kalshi_live)

    for s in series:
        if s['venue'] == 'Futuur' and s['points']:
            t, p = s['points'][-1]
            T[f'ft.{s["id"]}'] = f'{num(p, 1)}%'
            T[f'ft.{s["id"]}.note'] = f'Real-money price. Last price change {datetime.fromtimestamp(t, PACIFIC).strftime("%B %-d, %Y")}; checked {pacific_short(now)}.'

    def sections():
        finish_series_models(models, venues, {s['id']: s for s in series})
        live['html'] = render_sections(cfg, models)
    safe('ladder', sections)
    if 'html' not in live and prev.get('live', {}).get('html'):
        live['html'] = prev['live']['html']

    order = [entry_group(cfg['levels'], {'section': 'ladder', 'level': l['id']}) for l in cfg['levels']] + list(SECTION_GROUP.values())
    asof = max([now] + [p[0] for s in series for p in s['points']])
    return {'asof': asof, 'series': series, 'groupOrder': order, 'unavailable': prev.get('unavailable', []), 'live': live}, failures


def render(page, m, data):
    blob = json.dumps(data, ensure_ascii=False, separators=(',', ':')).replace('</', '<\\/')
    page = page[:m.start(2)] + blob + page[m.end(2):]
    text, fill = data['live']['text'], data['live']['fill']

    def sub_text(match):
        key = match.group(3)
        if key not in text:
            return match.group(0)
        return match.group(1) + html.escape(text[key], quote=False) + match.group(5)
    page = re.sub(r'(<(\w+)\b[^>]*\bdata-live="([^"]+)"[^>]*>)(.*?)(</\2>)', sub_text, page, flags=re.S)

    def sub_fill(match):
        key = match.group(1)
        return match.group(0) if key not in fill else re.sub(r'--p:[\d.]+%', f'--p:{fill[key]}%', match.group(0))
    page = re.sub(r'<i\b[^>]*\bdata-live-fill="([^"]+)"[^>]*>', sub_fill, page)
    for key, frag in data['live'].get('html', {}).items():
        page = re.sub(rf'(<!--live:{key}-->).*?(<!--/live:{key}-->)', lambda mm: mm.group(1) + frag + mm.group(2), page, flags=re.S)
    page = re.sub(r'(<time data-live="updated" datetime=")[^"]*"', rf'\g<1>{data["live"]["updated_iso"]}"', page)
    return page


def update_once():
    page, m, prev = load_page()
    data, failures = build(prev)
    new_page = render(page, m, data)
    tmp = PAGE + '.tmp'
    open(tmp, 'w', encoding='utf-8').write(new_page)
    os.replace(tmp, PAGE)
    open(DATA + '.tmp', 'w', encoding='utf-8').write(json.dumps(data, ensure_ascii=False, separators=(',', ':')))
    os.replace(DATA + '.tmp', DATA)
    print(f'[{datetime.now():%Y-%m-%d %H:%M:%S}] updated {len(data["series"])} series, asof {data["asof"]}'
          + (f'; {len(failures)} problem(s):\n  ' + '\n  '.join(failures) if failures else ''))
    return not failures


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--loop', type=int, metavar='SECONDS', help='keep running, updating every SECONDS')
    args = ap.parse_args()
    if not args.loop:
        sys.exit(0 if update_once() else 1)
    while True:
        try:
            update_once()
        except BaseException as e:
            if isinstance(e, KeyboardInterrupt):
                raise
            print('update failed:', e, file=sys.stderr)
        time.sleep(args.loop)


if __name__ == '__main__':
    main()
