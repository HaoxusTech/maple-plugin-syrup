"""Adapt researched rows to the same calendar and market checks as a configured feed."""


def documents(instrument, row):
    if row['instrument_id'] != instrument:
        raise ValueError('The source listing does not match.')
    sessions = row['sessions']
    calendar = {
        'schema': 'exchange-sessions/v1', 'exchange': row['exchange'],
        'market_zone': row['market_zone'], 'covered_through': row['covered_through'],
        'sessions': sessions,
    }
    market = {
        'schema': 'holding-observations/v1', 'instrument_id': instrument,
        'currency': row['currency'], 'retrieved_at': row['retrieved_at'],
        'history': {
            'basis': row['basis'], 'currency': row['currency'], 'market_zone': row['market_zone'],
            'source': row['source'],
            'sessions': [{'session': s['session'], 'split_adjusted_close': s['split_adjusted_close']}
                         for s in sessions if s.get('split_adjusted_close') is not None],
        },
        'facts': row.get('facts', []), 'opinions': row.get('opinions', []),
    }
    return calendar, market
