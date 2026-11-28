"""KairosWeb weekly structural simulation adapter (read-only).

The caller gets snapshot 07_PIVOTES and MCP 1D *closed* records. CL/O1
from 07 are never recertified. Archived cycle data is exploratory only.
"""
from datetime import date, datetime, timedelta, timezone

from wave_structure import (full_utc_weeks, fib_grid, post_o1_daily_low, WaveStructureError, positive)
from buy_weekly_policy import select_p1_p2_buy_impulse, published_buy_impulse
from structural_outliers import virtual_flash_cl

def published_forecast_context(token, published):
    """Dated published CL/O1 suffice for a hypothetical Forecast, not a trade.

    Does not certify weekly candidates or change any published pivot state.
    """
    from datetime import date
    import math
    cl=published.get('cycle_low')
    o1=(published.get('waves') or {}).get('o1') or {}
    try:
        low,high=float(cl),float(o1.get('price'))
        low_date=date.fromisoformat(published.get('cl_date'))
        high_date=date.fromisoformat(o1.get('date'))
        if not (math.isfinite(low) and math.isfinite(high) and 0<low<high and low_date<high_date):
            return None
    except (TypeError,ValueError,OverflowError):
        return None
    levels=fib_grid('O2',{'CL':low,'O1':high})
    return {'status':'FORECAST_MASTER_PUBLICADO','certified':False,
            'simulation_only':True,'operational_blocked':True,
            'quote_currency':'USDC' if token=='HYPE' else 'USDT',
            'history':{'status':'NOT_REQUIRED_FOR_PUBLISHED_FORECAST'},
            'levels':{'ref382':levels['O2C1'],'c1':levels['O2C2'],
                      'c2':levels['O2C3'],'ref786':levels['O2C4']},
            'anchors':{'CL':low,'CL_date':low_date.isoformat(),
                       'O1':high,'O1_date':high_date.isoformat(),
                       'O1_status':o1.get('status','PROPUESTO'),
                       'O1_source':'07_PIVOTES_PUBLICADO'}}


def resolve(token, published, archived, data, *, today=None):
    """Forecast O1 uses a retracement of the preceding CH to the proposed CL."""
    from wave_pivots import closed_days_after

    protected = (published.get('waves') or {}).get('o1') or {}
    fixed_o1 = protected.get('status') in ('VALIDADO', 'CONFIRMADO')
    fixed_cl = published.get('cl_status') in ('VALIDADO', 'CONFIRMADO')
    anchor = {}
    result = {'anchors': anchor, 'status': 'FORECAST_MACRO', 'certified': False,
              'quote_currency': 'USDC' if token == 'HYPE' else 'USDT'}
    today = today or datetime.now(timezone.utc).date()
    market = 'PUMP' if token == 'PUMPFUN' else token
    pair = f"{market}/{result['quote_currency']}"
    try:
        high = positive(archived.get('cycle_high'), 'CH')
        raw_day = archived.get('ch_date')
        # An explicit prior-cycle CH can be used provisionally without an exact week.
        high_day = None if raw_day is None and archived.get('user_cycle_high') is True else date.fromisoformat(raw_day)
        if (high_day is not None and high_day >= today) or not str(archived.get('market') or '').endswith(pair):
            raise ValueError('CH o mercado incompatible')
        anchor.update(CH=high, CH_date=high_day.isoformat() if high_day else None,
                      CH_source=archived.get('record_origin'))
    except (WaveStructureError, ValueError, TypeError):
        high = high_day = None

    try:
        low = positive(published.get('cycle_low'), 'CL')
        low_day = date.fromisoformat(published.get('cl_date'))
        if low_day > today:
            raise ValueError('Fecha futura')
    except (WaveStructureError, ValueError, TypeError):
        result['status'] = 'MISSING_DATED_CL'
        return result
    anchor.update(CL=low, CL_date=low_day.isoformat(), CL_source='07_PIVOTES')
    if fixed_o1:
        context = published_forecast_context(token, published)
        if context:
            return {**context, 'anchors': {**anchor, **context['anchors']}}
        return {**result, 'status': 'INVALID_PUBLISHED_O1'}

    if not fixed_cl:
        try:
            source = data.get('source')
            if source not in (('Hyperliquid Spot',) if token == 'HYPE' else ('KuCoin Spot', 'Binance Spot')):
                raise ValueError('Origen histórico incompatible')
            days = closed_days_after(data, low_day.isoformat(), today, source, market)
            later_weeks = full_utc_weeks(data.get('records', []))
            next_anchor = (published.get('waves') or {}).get('o1', {}).get('date')
            eligible = [week for week in later_weeks
                        if week['week_start'] > low_day.isoformat() and week['week_end'] < today.isoformat()
                        and (not next_anchor or week['low_date'] < next_anchor)]
            if days and eligible:
                trough = min(eligible, key=lambda week: (week['low'], week['low_date']))
                if trough['low'] < low:
                    low, low_day = trough['low'], date.fromisoformat(trough['low_date'])
                    anchor.update(CL=low, CL_date=low_day.isoformat(), CL_source=f'{source} · mínimo 1W UTC')
            result['weekly_checked'] = True
        except (WaveStructureError, ValueError, TypeError, KeyError, AttributeError):
            result['weekly_checked'] = False
    if high is None or (high_day is not None and high_day >= low_day) or high <= low:
        result['status'] = 'MISSING_COMPATIBLE_CH'
        for key in ('CH', 'CH_date', 'CH_source'):
            anchor.pop(key, None)
    return result


def resolve_long_term_buy(token, published, data, archived=None):
    """Compras simulation: dated P1 of any recognized state and weekly-max P2.

    P2 can be proposed; no other 5L/5R/BOS gate is applied to simulations.
    Other modes (including ordinary Ventas and Forecast) remain unrestricted.
    """
    authoritative=published_buy_impulse(published)
    if authoritative is not None:
        return {**authoritative,'history':{'status':'MASTER_PUBLICADO'},
                'quote_currency':'USDC' if token=='HYPE' else 'USDT'}
    deny={'status':'MCP_DATA_ERROR','eligible':False,'levels':None,
          'reason':'FUENTE_MCP_NO_VERIFICADA','mode':None,'history':{'status':'N/D'}}
    if data.get('status')!='OK' or data.get('closed_only') is not True or data.get('interval')!='1d':return deny
    if token=='HYPE':
        if data.get('source')!='Hyperliquid Spot' or data.get('pair')!='HYPE/USDC':return dict(deny,reason='VENUE_HYPE_INVALIDO')
    elif data.get('source') not in ('KuCoin Spot','Binance Spot'):return dict(deny,reason='VENUE_BINANCE_INVALIDO')
    if token=='VIRTUAL' and virtual_flash_cl(published.get('cycle_low'),published.get('cl_date')):
        return {**deny,'status':'BLOQUEADO','reason':'VIRTUAL_CL_FLASH_EXCLUIDO_REQUIERE_REVISION'}
    try:
        weeks=full_utc_weeks(data.get('records') or [])
        # P1 may be PROPUESTO for simulation; P2 is highest later FULL weekly high.
        decision=select_p1_p2_buy_impulse(weeks,published,archived)
        if not decision['eligible']:
            return {**decision,'history':{'status':'N/D'},'quote_currency':'USDC' if token=='HYPE' else 'USDT'}
        high=decision['anchors']['high']
        low=post_o1_daily_low(data.get('records') or [],high['date'])
        decision['history']={'status':'PROVISIONAL' if low['status']=='OBSERVED_POST_O1' else low['status'],
                             'estimated_o1_date':high['date'],'post_o1_min':low.get('low'),
                             'post_o1_min_date':low.get('date')}
        decision['quote_currency']='USDC' if token=='HYPE' else 'USDT'
        return decision
    except (WaveStructureError,ValueError,TypeError,KeyError) as exc:
        return {**deny,'reason':'INVALID_WEEKLY_SEQUENCE','detail':str(exc)[:140]}


def published_wave_levels(wave_pivots):
    """Reference levels shared by Balancer/Ventas/Compras/Forecast.

    Only when source 07_PIVOTES provides every dated anchor; no synthetic
    anchors, no use of historical C1/C2. Never actionable by itself.
    """
    from wave_structure import fib_grid, WaveStructureError
    requirements={'O2':('CL','O1'),'O3':('CL','O1','O2'),
                  'O4':('O2','O3'),'O5':('O2','O3','O4')}
    result={}
    for token,p in wave_pivots.items():
        waves=p.get('waves') or {}
        anchors={'CL':p.get('cycle_low')}
        dates={'CL':p.get('cl_date')}
        for key in ('O1','O2','O3','O4','O5'):
            row=waves.get(key.lower(),{})
            anchors[key]=row.get('price');dates[key]=row.get('date')
        grid={}
        for wave,needed in requirements.items():
            if all(anchors.get(k) and dates.get(k) for k in needed):
                try:
                    dd=[str(dates[k])[:10] for k in needed]
                    if dd!=sorted(dd) or len(set(dd))!=len(dd):continue
                    grid[wave]=fib_grid(wave,anchors)
                except (WaveStructureError,ValueError,TypeError):continue
        result[token]={'status':'PUBLISHED_REFERENCE_NON_EXECUTABLE',
                        'levels':grid,'dates':dates,'anchors':anchors}
    return result
