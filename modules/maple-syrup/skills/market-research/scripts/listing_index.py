"""Resolve saved holdings against a private index without editing the portfolio."""

import json
import re


def resolved(rows, path):
    try:
        index=json.loads(path.read_bytes()) if path.is_file() and not path.is_symlink() else []
    except (OSError,ValueError):
        index=[]
    if not isinstance(index,list):
        index=[]
    index=[item for item in index if isinstance(item,dict) and
           all(isinstance(v,str) for v in item.values()) and {'symbol','currency','exchange'}<=item.keys()]
    identities=set()
    # Claim explicit listings before considering name-only matches, in either input order.
    for row in sorted(rows, key=lambda item: not (item.get('instrument_id') and item.get('currency'))):
        keys={k:row[k].strip().upper() for k in ('symbol','company','currency','exchange','instrument_id')
              if isinstance(row.get(k),str) and row[k].strip()}
        if 'instrument_id' in keys and ':' in keys['instrument_id']:
            venue,ticker=keys['instrument_id'].split(':',1)
            keys.setdefault('exchange',venue)
            keys.setdefault('symbol',ticker)
        if not {'exchange','symbol','currency'}<=keys.keys():
            matches=[item for item in index if keys.keys() & {'symbol','company'} and
                     all(item.get(k,'').strip().upper()==v for k,v in keys.items() if k!='instrument_id' and
                         (k!='company' or 'symbol' not in keys or 'company' in item))]
            if len(matches)==1:
                keys.update({k:v.upper() for k,v in matches[0].items() if k in ('exchange','symbol','currency')})
        instrument=keys.get('exchange','')+':'+keys.get('symbol','')
        currency=keys.get('currency','')
        if (not re.fullmatch(r'[A-Z0-9]{4}:[A-Z0-9][A-Z0-9./-]{0,23}',instrument)
                or not re.fullmatch(r'[A-Z]{3}',currency) or instrument in identities
                or keys.get('instrument_id',instrument)!=instrument):
            yield row,None
            continue
        identities.add(instrument)
        yield row,(instrument,currency)
