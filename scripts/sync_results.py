"""Reconcile completed predictions outside Cloudflare's shared API egress IPs."""
import json
import os
import urllib.error
import urllib.parse
import urllib.request

from history.providers import JsonClient, ProviderError, RequestBudgetExceeded


def normalize(raw):
    if not isinstance(raw, dict) or type(raw.get('radiant_win')) is not bool:
        return None
    result = {key: raw.get(source) for key, source in (
        ('match_id', 'match_id'), ('league_id', 'leagueid'),
        ('radiant_team_id', 'radiant_team_id'), ('dire_team_id', 'dire_team_id'))}
    if any(type(value) is not int or value <= 0 for value in result.values()):
        return None
    duration = raw.get('duration')
    if duration is not None and (type(duration) is not int or not 0 <= duration <= 7 * 86400):
        return None
    return {**result, 'radiant_win': raw['radiant_win'], 'duration': duration,
            'outcome': 'completed', 'source': 'opendota'}


def sync(url, secret):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != 'https' or not parsed.netloc or not secret:
        raise ValueError('Provide an HTTPS model upload URL and update secret')
    endpoint = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, '/admin/results', '', ''))

    def worker(after='', rows=None):
        req = urllib.request.Request(endpoint + ('?after=' + after if rows is None else ''),
            data=None if rows is None else json.dumps(rows).encode(), headers={
                'Authorization': 'Bearer ' + secret, 'Content-Type': 'application/json',
                'User-Agent': 'PickerBot/0.1 (result reconciliation)', 'Cache-Control': 'no-cache'})
        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            code = error.code
            error.close()
            raise RuntimeError(f'Result sync HTTP {code}') from None

    pending, after = [], ''
    for _ in range(10):
        page = worker(after)
        if not isinstance(page, list):
            raise ValueError('Invalid pending results response')
        pending.extend(page)
        if len(page) < 50:
            break
        after = page[-1]['match_id']
    if not pending:
        return {'pending': 0, 'updated': 0}
    api = JsonClient('https://api.opendota.com/api', 'OpenDota results', min_interval=1.2, max_requests=120)
    recent = {}
    try:
        for raw in api.get('/proMatches'):
            row = normalize(raw)
            if row:
                recent[str(row['match_id'])] = row
    except RequestBudgetExceeded:
        return {'pending': len(pending), 'updated': 0, 'provider_limited': True}
    except ProviderError:
        pass
    resolved = []
    for expected in pending:
        match_id = expected['match_id']
        result = recent.get(match_id)
        if result is None:
            try:
                result = normalize(api.get('/matches/' + match_id))
            except RequestBudgetExceeded:
                break
            except ProviderError:
                continue
        if result and all(str(result[key]) == str(expected[key]) for key in (
                'match_id', 'league_id', 'radiant_team_id', 'dire_team_id')):
            resolved.append(result)
    updated = 0
    for offset in range(0, len(resolved), 25):
        updated += worker(rows=resolved[offset:offset+25])['updated']
    return {'pending': len(pending), 'confirmed': len(resolved), 'updated': updated}


if __name__ == '__main__':
    print(json.dumps(sync(os.environ.get('MODEL_UPLOAD_URL', ''), os.environ.get('MODEL_UPDATE_SECRET', ''))))
