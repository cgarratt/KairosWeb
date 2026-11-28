"""Shared Google Sheets features: multi-timeframe alert inbox, receipts, and controlled settings writes.

Credentials: read-only KAIROS_GOOGLE_SERVICE_ACCOUNT_JSON (existing), and optional
separate KAIROS_GOOGLE_WRITER_JSON with Editor permission ONLY on Master.
No fallback to an embedded snapshot, SQLite inbox, or local JSON.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
import math
import os
import re
import threading
from urllib.parse import quote

from forecast_fibo_policy import (STAGE_KEYS, DEFAULTS, stringify_weights, parse_weights, ForecastAllocationError,
    TRANCHE_KEYS, TRANCHES, ALL_TRANCHE_KEYS, STAGE_FOR_KEY, validate_weights, defaults_from_master)
from google_sheets_master import (SHEET_ID_DEFAULT, SHEETS, SheetDataError, parse_master, _remote_data,
    HOMOLOGATION_HEADERS, HOMOLOGATION_HISTORY_RANGE, homologation_certificate)
from wave_pivots import WAVES, PRICE_COLS, DATE_COLS, STATE_COLS, HEADERS, wave_row, date_iso, WavePivotError, CL_STATUS_COL, CL_STATES, PIVOT_STATES, normalized_status
from cl_validation import verify_review
from orders_fibo_allocation import OrderAllocationError, parameter_key, validate_allocation

SPREADSHEET_HOST = "https://sheets.googleapis.com/v4/spreadsheets"
INBOX_SHEETS = {
    'runs': "'15_ALERTAS_RUNS'!A1:T1500",
    'events': "'16_ALERTAS_EVENTOS'!A1:V2000",
    'receipts': "'17_ALERTAS_LECTURAS'!A1:E2000",
}
WRITE_LOCK = threading.Lock()
EDITABLE_PARAM_KEYS = frozenset({
    'DRIFT_BAND_RELATIVE_PCT','STRUCTURAL_USDT_TARGET',
    'O3_BTC_PROCEEDS_FRACTION','O3_USDT_PROCEEDS_FRACTION',
    'O5_BTC_PROCEEDS_FRACTION','O5_USDT_PROCEEDS_FRACTION',
    'RISK_REWARD_MIN','QF_MARGIN_CAP_PER_POSITION',
    'QF_ACCOUNT_RISK_PER_TRADE','QF_ACCOUNT_RISK_TOTAL',
    'MAX_LEVERAGE','MAX_OPEN_POSITIONS',
    'TRIGGER_STRICT_GT','PROXIMITY_BAND',
}) | ALL_TRANCHE_KEYS
RESERVE_CAP_KEYS = frozenset(('BALANCER_MAX_PORTFOLIO_FRACTION','TRADING_MAX_PORTFOLIO_FRACTION'))
CAPITAL_TARGET_SEGMENTS = ('HODL + Core','Exchange','Liquidez','Trading')
# Percentages refer to the LIQUIDITY SLEEVE, not physical USDT/QF balances.
# These keys are absent from legacy MASTER revisions; their default is only an
# administrator-reviewed draft from the approved interface reference.
GOAL_LIQ_KEYS = {
    'usdt':'PORTFOLIO_LIQ_USDT_FRACTION',
    'balancer':'PORTFOLIO_LIQ_BALANCER_FRACTION',
    'trading':'PORTFOLIO_LIQ_TRADING_FRACTION',
}
GOAL_LIQ_DRAFT = {'usdt':0.70,'balancer':0.20,'trading':0.10}

VALID_CATEGORIES = frozenset(('units','targets','tier_custody','liquidity','capital_targets','parameters','pivots','portfolio_goals','orders_fibo'))


class SettingsError(ValueError):
    pass


class HomologationWorkflowError(SettingsError):
    """Safe, phase-tagged failure; does not expose Google credentials or raw HTTP."""
    def __init__(self, code, phase, message, *, write_may_have_committed=False):
        super().__init__(message)
        self.code=code
        self.phase=phase
        self.write_may_have_committed=bool(write_may_have_committed)


def _homologation_upstream_failure(exc, phase, *, may_commit=False):
    """Preserve actionable category without relaying provider response or secrets."""
    detail=str(exc)
    if 'HTTP 403' in detail:
        return HomologationWorkflowError('HOM_WRITER_FORBIDDEN',phase,
            'Google Sheets denegó la operación (403). Verifica que la cuenta editora de Render tenga permiso de Editor sobre el MASTER.',
            write_may_have_committed=may_commit)
    if 'HTTP 404' in detail:
        return HomologationWorkflowError('HOM_MASTER_NOT_FOUND',phase,
            'No se encontró el MASTER con la identidad configurada en Render; verifica KAIROS_GOOGLE_SHEET_ID y permisos.',
            write_may_have_committed=may_commit)
    if 'HTTP 400' in detail:
        return HomologationWorkflowError('HOM_WRITE_REQUEST_INVALID',phase,
            'Google Sheets rechazó la estructura de la operación (400). Revisa pestaña 25, dimensiones y logs del servidor.',
            write_may_have_committed=may_commit)
    if 'READ_DISABLED' in detail or 'missing' in detail.lower() or 'READ_' in detail:
        return HomologationWorkflowError('HOM_READ_UNAVAILABLE',phase,
            'No se pudieron leer los datos del MASTER. Verifica las credenciales de lectura y la conexión Google Sheets.',
            write_may_have_committed=may_commit)
    return HomologationWorkflowError('HOM_UPSTREAM_UNAVAILABLE',phase,
        'No fue posible consultar o escribir el MASTER. Revisa el identificador del incidente en los logs privados.',
        write_may_have_committed=may_commit)


def _id():
    value=os.getenv('KAIROS_GOOGLE_SHEET_ID',SHEET_ID_DEFAULT).strip()
    if not value or not all(ch.isalnum() or ch in '-_' for ch in value):
        raise SettingsError('KAIROS_GOOGLE_SHEET_ID incorrecto')
    return value


def _session(write=False):
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    if write:
        raw=os.getenv('KAIROS_GOOGLE_WRITER_JSON','').strip()
        if not raw:
            raise SettingsError('WRITE_DISABLED: falta configurar KAIROS_GOOGLE_WRITER_JSON en Render')
        scope='https://www.googleapis.com/auth/spreadsheets'
    else:
        raw=os.getenv('KAIROS_GOOGLE_SERVICE_ACCOUNT_JSON','').strip()
        if not raw:
            raise SettingsError('READ_DISABLED: falta KAIROS_GOOGLE_SERVICE_ACCOUNT_JSON')
        scope='https://www.googleapis.com/auth/spreadsheets.readonly'
    try:
        credentials=service_account.Credentials.from_service_account_info(json.loads(raw),scopes=[scope])
    except (ValueError,KeyError,TypeError) as exc:
        raise SettingsError('Credenciales Google no válidas') from exc
    return AuthorizedSession(credentials)


def _api(method, suffix, *, write=False, params=None, payload=None):
    session=_session(write=write)
    try:
        r=session.request(method, f'{SPREADSHEET_HOST}/{quote(_id(),safe="")}{suffix}',
                          params=params,json=payload,timeout=25)
        if r.status_code>=400:
            raise SettingsError('Google Sheets HTTP '+str(r.status_code))
        return r.json()
    finally:
        session.close()


def read_ranges(ranges):
    """Read source records using read-only service identity; no cached fallback."""
    response=_api('GET','/values:batchGet',params=[('ranges',x) for x in ranges.values()]+[('valueRenderOption','UNFORMATTED_VALUE')])
    vr=response.get('valueRanges') or []
    if len(vr)!=len(ranges):raise SettingsError('Google Sheets devolvió rangos incompletos')
    return {k:vr[i].get('values',[]) for i,k in enumerate(ranges)}


def _header_records(rows):
    if not rows:return []
    keys=[str(x).strip() for x in rows[0]]
    return [{k:(r[i] if i<len(r) else None) for i,k in enumerate(keys) if k} for r in rows[1:] if r and r[0]]


# Notification visibility is stricter than the archival KairosGPT event ledger.
# Never turn WATCH, PRECONFIRMADO or provisional BSI/TradingBot signals into orders.
_ACTIONABLE_STATES = frozenset(('READY','ACCIONABLE','CERTIFICADA','VALIDADA','APROBADA','LISTA_PARA_REVISION'))
_APPROVED_CERT = frozenset(('CERTIFICADA','CERTIFICADO','VALIDADA','VERIFICADA','APROBADA'))
_FORBIDDEN_ACTION = ('NO ORDEN','SIN CAJA','NO ELEGIBLE','NO VERIFICADO','NO CERTIFICAD',
                     'SEGUIMIENTO','ESPERAR DATOS','SIN PRESUPUESTO','PENDIENTE CERTIFIC')


def alert_category(event, *, bsi_enabled=False):
    """Fail-closed interpretation of explicitly certified actions only.

    Return a category or None. The ledger has separate fields for action type,
    state, certification, level and budget: all required constraints are checked.
    Even a text saying BUY cannot promote a noncertified event.
    """
    state=str(event.get('estado_evento') or '').upper().strip()
    kind=str(event.get('tipo_alerta') or '').upper().strip()
    cert=str(event.get('certificacion') or '').upper().strip()
    action=str(event.get('accion_sugerida') or '').upper().strip()
    if state not in _ACTIONABLE_STATES or not action or any(t in action for t in _FORBIDDEN_ACTION):
        return None
    try:
        level=float(event.get('nivel_usdt') or 0)
        budget=float(event.get('usdt_preparar') or 0)
        if not(math.isfinite(level) and math.isfinite(budget) and level>=0 and budget>=0):return None
    except (ValueError,TypeError):return None
    if kind.startswith('BSI_') or kind in ('BSI_SELL','VENTA_BSI'):
        if not bsi_enabled or cert not in _APPROVED_CERT or level<=0 or not any(t in action for t in ('VENDER','VENTA','SELL')):
            return None
        return 'BSI SELL'
    if kind.startswith('TRADINGBOT_'):
        if cert not in ('CERTIFICADA_QF','VERIFICADA_QF','READY_QF') or level<=0 or not all(t in action for t in ('SL','TP')):
            return None
        return 'TRADINGBOT READY'
    if cert not in _APPROVED_CERT:return None
    if kind in ('PREPARAR_LIQUIDEZ','LIQUIDEZ_PREPARAR','RESERVAR_USDT'):
        return 'PREPARAR LIQUIDEZ' if budget>0 and level>0 and any(t in action for t in ('PREPARAR','RESERVAR')) else None
    if kind=='COMPRA' or kind.startswith('COMPRA_') or kind=='BUY_READY':
        return 'COMPRA' if level>0 and budget>0 and any(t in action for t in ('COMPRA','COMPRAR','BUY','LIMIT')) else None
    if kind=='VENTA' or kind.startswith('VENTA_') or kind=='SELL_READY':
        return 'VENTA' if level>0 and any(t in action for t in ('VENDER','VENTA','SELL')) and any(ch.isdigit() for ch in action) else None
    return None


ALERT_TIMEFRAMES = frozenset(('1H', '4H', '1D'))
_INFO_1H_KINDS = frozenset(('NIVEL_PROXIMO','NIVEL_TOCADO','REQUIERE_REVISION'))
_INFO_4H_KINDS = frozenset(('BREAK_BAJISTA','BREAK_ALCISTA','NUEVA_ESTRUCTURA'))
_INFO_1D_KINDS = frozenset(('NUEVA_ONDA','RECALCULO_MACRO','BALANCER_ACCION',
                            'BSI_ACCION','LIQUIDEZ_CRITICA'))
_NO_NOTIFICATION_KINDS = frozenset(('SIN_ALERTA','SIN_ALERTAS','SIN_EVENTOS','DATA_ERROR',
                                     'ERROR','RESUMEN','HEARTBEAT'))


def _timeframe_filter(frame):
    if frame is None or (isinstance(frame,str) and frame.strip().upper() in ('','ALL','TODOS')):
        return None
    if not isinstance(frame,str) or frame.strip().upper() not in ALERT_TIMEFRAMES:
        raise SettingsError('timeframe inválido: usar 1H, 4H o 1D')
    return frame.strip().upper()


def _alert_notice_category(event, frame, *, bsi_enabled=False):
    """Classify informative ledger events without certifying a trade.

    Legacy 1H trading actions still require the strict certification check.
    New market/structure/macro alerts may be displayed as informative WATCH.
    """
    kind=str(event.get('tipo_alerta') or '').strip().upper()
    if not re.fullmatch(r'[A-Z][A-Z0-9_]{2,79}',kind) or kind in _NO_NOTIFICATION_KINDS:
        return None, False
    if frame=='1H':
        if kind in _INFO_1H_KINDS or kind.startswith(('FILL_','NIVEL_','REQUIERE_REVISION_')):
            return ('FILL / REVISIÓN' if kind.startswith('FILL_') else 'NIVEL / REVISIÓN'),False
        classified=alert_category(event,bsi_enabled=bsi_enabled)
        # Preserve the historical rule: noncertified COMPRA/VENTA/BSI SELL
        # never enter the bell as execution-ready recommendations.
        return classified,classified is not None
    if frame=='4H':
        return ('ESTRUCTURA 4H' if kind in _INFO_4H_KINDS or
                kind.startswith(('BREAK_','NUEVA_','ESTRUCTURA_')) else 'ALERTA 4H'),False
    if frame=='1D':
        return ('CICLO / PORTAFOLIO 1D' if kind in _INFO_1D_KINDS or
                kind.startswith(('RECALCULO_','NUEVA_','BALANCER_','BSI_','LIQUIDEZ_'))
                else 'ALERTA 1D'),False
    return None,False


# The existing event ledger A:U has no dedicated generating-mode field.
# Column V (modo_origen), when populated by a future publisher, is preferred.
# Otherwise infer only unambiguous event/rule prefixes. A 4H structural
# break alone is NOT proof that TradingBot generated the notification.
_ALERT_MODE_NAMES = {
    'BALANCER': 'Balancer', 'TRADINGBOT': 'TradingBot',
    'COMPRAS': 'Compras', 'VENTAS': 'Ventas', 'BSI': 'BSI',
    'FORECAST': 'Forecast', 'CICLOS': 'Ciclos',
    'ALERTAS': 'Alertas',
}


def _alert_origin_mode(event):
    """Return (visible label, traced-to-explicit/source-specific rule)."""
    for field in ('modo_origen', 'modulo_origen', 'modo', 'modulo'):
        mode = str(event.get(field) or '').upper().replace('-', '').replace('_','').strip()
        if mode in _ALERT_MODE_NAMES:
            return _ALERT_MODE_NAMES[mode], True
    kind = str(event.get('tipo_alerta') or '').upper().strip()
    rule = str(event.get('regla_clave') or '').upper().strip()
    if kind.startswith('BALANCER_') or rule.startswith('BALANCER_'):
        return 'Balancer', True
    if kind.startswith('TRADINGBOT_') or rule.startswith(('TRADINGBOT_', 'TB_')):
        return 'TradingBot', True
    if kind.startswith('BSI_') or rule.startswith('BSI_'):
        return 'BSI', True
    if re.search(r'(?<![A-Z0-9])O[24]C[1-4](?![A-Z0-9])',rule):
        return 'Compras', True
    if re.search(r'(?<![A-Z0-9])O[35]V[1-4](?![A-Z0-9])',rule):
        return 'Ventas', True
    # Source type itself identifies the generating mode only in unambiguous cases.
    if kind in ('COMPRA', 'BUY_READY') or kind.startswith('COMPRA_LIMIT_'):
        return 'Compras', True
    if kind in ('VENTA', 'SELL_READY') or kind.startswith('VENTA_LIMIT_'):
        return 'Ventas', True
    return 'Alertas', False


def alert_inbox(blocks, limit=150, *, bsi_enabled=False, timeframe=None):
    """Unified 1H/4H/1D unread inbox, with informative events clearly nonexecutible.

    The corrida's timeframe is authoritative, and differing event marco is rejected.
    Latest-by-signal deduplication is scoped to timeframe; reading a newer
    duplicate must not cause an older one to reappear.
    """
    requested=_timeframe_filter(timeframe)
    runs={str(r.get('corrida_id')):str(r.get('marco') or '').upper().strip()
          for r in _header_records(blocks['runs'])
          if str(r.get('corrida_id') or '').strip() and
          str(r.get('marco') or '').upper().strip() in ALERT_TIMEFRAMES}
    seen={str(r.get('evento_id','')) for r in _header_records(blocks['receipts']) if r.get('leido_utc')}
    gathered=[]
    for x in _header_records(blocks['events']):
        eid=str(x.get('evento_id') or '').strip()
        frame=runs.get(str(x.get('corrida_id') or ''))
        if not eid or not frame or (requested and frame!=requested):continue
        declared=str(x.get('marco') or frame).upper().strip()
        if declared!=frame:continue
        category,trade_ready=_alert_notice_category(x,frame,bsi_enabled=bsi_enabled)
        if category is None:continue
        try:dt=datetime.fromisoformat(str(x['creado_utc']).replace('Z','+00:00'))
        except (KeyError,ValueError,TypeError):continue
        if dt.tzinfo is None:continue
        kind=str(x.get('tipo_alerta') or '').upper().strip()
        origin_mode,mode_identified=_alert_origin_mode(x)
        token=str(x.get('token') or '').strip() or ('PORTAFOLIO' if frame=='1D' else 'MERCADO')
        action=str(x.get('accion_sugerida') or '').strip()
        signal=str(x.get('clave_senal') or '').strip()
        # Every FILL_* is a separate ledger event, even if identical symbols/levels.
        if kind.startswith('FILL_'):
            key=(frame,eid)
        elif trade_ready and frame=='1H':
            # Legacy certified instructions dedupe by material action, not by
            # changing ledger signal IDs (preserves preexisting receipt logic).
            key=(frame,category,token,action.upper(),str(x.get('nivel_usdt') or ''),
                 str(x.get('usdt_preparar') or ''))
        else:
            key=(frame,token,kind,signal or (action.upper(),str(x.get('nivel_usdt') or ''),
                                            str(x.get('usdt_preparar') or '')))
        gathered.append((key, {'id':eid,'token':token,'created_utc':dt.astimezone(timezone.utc).isoformat().replace('+00:00','Z'),
                       'action':action,'state':str(x.get('estado_evento') or ''),
                       'certification':str(x.get('certificacion') or ''),'category':category,
                       'kind':kind,'timeframe':frame,'mode':origin_mode,
                       'mode_identified':mode_identified,
                       'spot_usdt':x.get('spot_usdt'),'level_usdt':x.get('nivel_usdt'),
                       'usdt_prepare':x.get('usdt_preparar'), 'run_id':str(x.get('corrida_id') or ''),
                       'source':'KAIROSGPT_GOOGLE_SHEETS','is_trade_ready':trade_ready}))
    gathered.sort(key=lambda x:(x[1]['created_utc'],x[1]['id']),reverse=True)
    records=[];dedupe=set()
    for key, record in gathered:
        if key in dedupe:continue
        dedupe.add(key)
        if record['id'] in seen:continue
        records.append(record)
    counts={frame:sum(r['timeframe']==frame for r in records) for frame in ('1H','4H','1D')}
    return {'status':'OK','source':'KAIROSGPT_GOOGLE_SHEETS','scope':'UNREAD_1H_4H_1D',
            'timeframe':requested or 'ALL','timeframe_counts':counts,
            'unread_count':len(records),'records':records[:limit] if limit is not None else records,
            'limited':limit is not None and len(records)>limit}


def _bsi_selling_approved():
    """BSI SELL is gated by BOTH approved policies and 12/12 reconciled data.

    A policy flag alone cannot certify legacy anchors or unmonetized HWM.
    The full 4H baseline UTC must be aligned for all twelve instruments.
    """
    try:
        blocks=read_ranges({
          'parameters':"'12_PARAMETROS_KAIROS'!A4:J230",
          'bsi':"'09_BSI'!A4:K16",
        })
        rows=blocks['parameters']
        pairs={str(r[1]):str(r[5]) for r in rows[1:] if len(r)>5 and r[1] in ('BASELINE_STATUS','HISTORICAL_ANCHOR_MIGRATION')}
        if len(pairs)!=2 or not all(v=='APROBADO' for v in pairs.values()):return False
        bsi=blocks['bsi']
        if len(bsi)!=13:return False
        dates=set();tokens=set()
        for row in bsi[1:]:
            if len(row)<10 or not row[0] or row[5] in (None,'') or row[6] in (None,'') or row[7] in (None,''):
                return False
            if str(row[9]).upper() not in ('CERTIFICADO','OPERATIVO_CERTIFICADO','HOMOLOGADO'):
                return False
            if not math.isfinite(float(row[5])) or not math.isfinite(float(row[7])):
                return False
            dates.add(str(row[6]));tokens.add(str(row[0]))
        return len(dates)==1 and len(tokens)==12 and len(bsi)==13
    except Exception:
        return False

def unread_alerts(timeframe=None):
    result=alert_inbox(read_ranges(INBOX_SHEETS),bsi_enabled=_bsi_selling_approved(),timeframe=timeframe)
    result['can_mark_read']=bool(os.getenv('KAIROS_GOOGLE_WRITER_JSON'))
    return result


def mark_alert_read(event_id):
    if not isinstance(event_id,str) or not event_id or len(event_id)>180:
        raise SettingsError('evento_id no válido')
    with WRITE_LOCK:
        blocks=read_ranges(INBOX_SHEETS)
        # Only accept IDs backed by a matching valid timeframe in the ledger.
        # Legacy 1H receipt compatibility is retained even for informational
        # WATCH events not displayed by the bell's explicit notification filter.
        runs={str(r.get('corrida_id')):str(r.get('marco') or '').upper().strip()
              for r in _header_records(blocks['runs'])
              if str(r.get('marco') or '').upper().strip() in ALERT_TIMEFRAMES}
        frame=None
        for item in _header_records(blocks['events']):
            if str(item.get('evento_id') or '')!=event_id:continue
            candidate=runs.get(str(item.get('corrida_id') or ''))
            if candidate and str(item.get('marco') or candidate).upper().strip()==candidate:
                frame=candidate
                break
        if frame is None:raise SettingsError('Evento 1H/4H/1D no encontrado o marco inconsistente')
        existing={str(x.get('evento_id')) for x in _header_records(blocks['receipts'])
                  if x.get('leido_utc')}
        if event_id in existing:
            return {'status':'OK','id':event_id,'already_read':True}
        now=datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
        sheet_ids=_sheet_ids()
        if '17_ALERTAS_LECTURAS' not in sheet_ids:raise SettingsError('Falta hoja de lecturas')
        row=[event_id,now,'KairosWeb','LEIDO',frame]
        request={'appendCells':{'sheetId':sheet_ids['17_ALERTAS_LECTURAS'],
                                'rows':[{'values':[{'userEnteredValue':{'stringValue':v}} for v in row]}],
                                'fields':'userEnteredValue'}}
        _api('POST',':batchUpdate',write=True,payload={'requests':[request]})
        return {'status':'OK','id':event_id,'timeframe':frame,'read_utc':now}


def mark_all_alerts_read(timeframe=None):
    """One append-only, idempotent Sheets batch for unread 1H/4H/1D notifications."""
    requested=_timeframe_filter(timeframe)
    with WRITE_LOCK:
        blocks=read_ranges(INBOX_SHEETS)
        unread=alert_inbox(blocks,limit=None,bsi_enabled=_bsi_selling_approved(),timeframe=requested)['records']
        if not unread:
            return {'status':'OK','marked':0,'already_read':True,'timeframe':requested or 'ALL'}
        if len(unread)>1800:
            raise SettingsError('Demasiados eventos; revisar el rango histórico antes de confirmar lectura')
        now=datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
        sheet_ids=_sheet_ids()
        if '17_ALERTAS_LECTURAS' not in sheet_ids:raise SettingsError('Falta hoja de lecturas')
        rows=[]
        for e in unread:
            row=[e['id'],now,'KairosWeb','LEIDO',e['timeframe']]
            rows.append({'values':[{'userEnteredValue':{'stringValue':v}} for v in row]})
        _api('POST',':batchUpdate',write=True,payload={'requests':[{'appendCells':{
            'sheetId':sheet_ids['17_ALERTAS_LECTURAS'],'rows':rows,'fields':'userEnteredValue'}}]})
        return {'status':'OK','marked':len(rows),'timeframe':requested or 'ALL','read_utc':now}


def _sheet_ids():
    response=_api('GET','',params={'fields':'sheets(properties(sheetId,title))'})
    return {s['properties']['title']:s['properties']['sheetId'] for s in response.get('sheets',[]) if s.get('properties')}


def _numeric(value, label):
    if type(value) not in (int,float) or not math.isfinite(value) or value<0:
        raise SettingsError(f'{label}: ingresar un número >= 0')
    return float(value)


def _a1num(v):
    if v==int(v):return int(v)
    return v


def _set(blocks,name,row,col,value):
    k=SHEETS[name];rows=blocks[k]
    while len(rows)<=row:rows.append([])
    while len(rows[row])<=col:rows[row].append(None)
    rows[row][col]=value


def _find_row(blocks,name,key,*,column=0):
    for index,row in enumerate(blocks[SHEETS[name]]):
        if len(row)>column and row[column]==key:return index
    raise SettingsError(f'{name}: fila {key} no encontrada')


def _get(blocks,name,row,col):
    a=blocks[SHEETS[name]]
    return a[row][col] if len(a)>row and len(a[row])>col else None


def _sval(value):
    if value is None:return {}
    if type(value)==bool:return {'userEnteredValue':{'boolValue':value}}
    if type(value) in (int,float):return {'userEnteredValue':{'numberValue':value}}
    return {'userEnteredValue':{'stringValue':str(value)}}


def _ensure_one(value, prefix):
    if not isinstance(value,list) or not value or len(value)>36 or any(not isinstance(r,dict) for r in value):
        raise SettingsError(f'{prefix}: cambios inválidos o demasiados')


def portfolio_goals_data(raw):
    """Single sourced management objectives, never a proxy for physical balances."""
    pos=[r for r in raw[SHEETS['positions']][1:] if r and r[0] in ('BTC','ETH','SOL','LINK','HYPE','HBAR','SUI','ONDO','PUMPFUN','PLUME','VIRTUAL','PEPE')]
    active = [r for r in pos if not (r[2] == 'RETIRADO' and r[3] == r[7] == 0)]
    active_tiers = sorted({r[2] for r in active})
    if not active_tiers or any(tier not in ('T1', 'T2', 'T3') for tier in active_tiers):
        raise SettingsError('02_POSICIONES: Tier activo inválido')
    tiers = {tier: sum(float(r[3]) for r in active if r[2] == tier) for tier in active_tiers}
    custody={r[0]:{'hodl':float(r[1]),'core':float(r[2]),'exchange':float(r[3])}
             for r in raw[SHEETS['custody']][1:] if r and r[0] in tiers}
    if custody.keys() != tiers.keys():
        raise SettingsError('04_CUSTODIA: falta la política de un Tier activo')
    base={r[0]:float(r[1]) for r in raw[SHEETS['integral']] if r and r[0] in ('Capital inicial histórico',)+CAPITAL_TARGET_SEGMENTS}
    capital=base['Capital inicial histórico']
    if capital<=0:raise SettingsError('08_INTEGRAL: capital histórico inválido')
    crypto=(base['HODL + Core']+base['Exchange'])/capital
    liquidity=(base['Liquidez']+base['Trading'])/capital
    params={r[1]:r for r in raw[SHEETS['parameters']][1:] if len(r)>5 and r[1]}
    physical=sum(float(r[1]) for r in raw[SHEETS['liquidity']][1:] if len(r)>2 and r[2] in ('OPERATIVO','TRADING_QF'))
    operating=sum(float(r[1]) for r in raw[SHEETS['liquidity']][1:] if len(r)>2 and r[2]=='OPERATIVO')
    from liquidity_reserves import (LiquidityPolicyError, balancer_reserve_disabled,
                                    reserve_caps_from_master, balancer_purchase_threshold)
    policy = {key: {'value': row[2], 'status': row[5]} for key, row in params.items()}
    try:
        disabled = balancer_reserve_disabled(policy)
        if disabled:
            liq, complete, assignment, min_o2, caps = None, False, 0., None, {}
        else:
            complete=all(k in params for k in GOAL_LIQ_KEYS.values())
            if complete:
                liq={name:float(params[key][2]) for name,key in GOAL_LIQ_KEYS.items()}
                if any(params[key][5]!='APROBADO' for key in GOAL_LIQ_KEYS.values()) or abs(sum(liq.values())-1)>1e-8 or any(not 0<=v<=1 for v in liq.values()):
                    raise SettingsError('El reparto de liquidez publicado es inválido')
            elif any(k in params for k in GOAL_LIQ_KEYS.values()):
                raise SettingsError('Reparto de liquidez publicado incompleto')
            else:
                liq=GOAL_LIQ_DRAFT.copy()
            caps=reserve_caps_from_master(policy) or {}
            min_o2=balancer_purchase_threshold(policy)
            assignment=min(round(physical*liq['balancer'],2),operating) if complete else 0.
    except LiquidityPolicyError as exc:
        raise SettingsError(str(exc)) from exc
    return {'balancer_reserve_disabled':disabled, 'balancer_min_o2_o4_fraction':min_o2,
            'balancer_min_o2_o4_published':not disabled and 'BALANCER_MIN_O2_O4_PORTFOLIO_FRACTION' in params,
            'portfolio':{'crypto':crypto,'liquidity':liquidity},'tiers':tiers,
            'liquidity_mix':liq,'custody':custody,'liquidity_mix_published':complete,
            'token_targets':[{'token':r[0],'tier':r[2],'target':float(r[3])} for r in active],
            'capital_historical_reference':capital,
            'usdt_operating_actual':operating, 'usdt_physical_actual':physical,
            'balancer_assigned_usdt':assignment,
            'balancer_assignment_published':complete,
            'reserve_caps': caps,
            'balancer_assignment_source':'DISABLED' if disabled else ('BASE_BEFORE_SPOT_CAP' if complete else 'PENDING_APPROVAL')}


def _goal_fraction(value,label):
    value=_numeric(value,label)
    if value>1:raise SettingsError(label+': no puede superar 100%')
    return value


def _goal_sum(name,values):
    if abs(sum(values)-1)>1e-8:
        raise SettingsError(name+': los porcentajes deben sumar 100%')


def _goal_entries(entries, published):
    expected = {row['token']: row['tier'] for row in published['token_targets']}
    active_tiers = tuple(published['tiers'])
    if len(entries) != 4 + len(active_tiers):
        raise SettingsError('Objetivos: faltan grupos del portafolio o de los tiers activos')
    groups={};custody={};token_targets=None
    for e in entries:
        g=e.get('group')
        if g=='token_targets' and token_targets is None:
            token_targets=e.get('targets')
        elif g=='custody':
            t=e.get('tier')
            if t not in active_tiers or t in custody:raise SettingsError('Custodia: Tier ausente o duplicado')
            custody[t]={f:_goal_fraction(e.get(f),t+' '+f) for f in ('hodl','core','exchange')}
        elif g in ('portfolio','tiers','liquidity') and g not in groups:groups[g]=e
        else:raise SettingsError('Grupo de objetivos desconocido o duplicado')
    if set(groups)!=set(('portfolio','tiers','liquidity')) or set(custody)!=set(active_tiers):
        raise SettingsError('Faltan grupos de objetivos o custodias')
    portfolio={f:_goal_fraction(groups['portfolio'].get(f),'Portafolio '+f) for f in ('crypto','liquidity')}
    tiers={t:_goal_fraction(groups['tiers'].get(t), 'Peso '+t) for t in active_tiers}
    liquid=None
    if published['balancer_reserve_disabled']:
        if set(groups['liquidity']) != {'group'}:
            raise SettingsError('La política publicada tiene desactivados estos parámetros de reserva')
    else:
        liquid={f:_goal_fraction(groups['liquidity'].get(f),'Liquidez '+f) for f in ('usdt','balancer','trading')}
        _goal_sum('Liquidez / Reservas',list(liquid.values()))
    _goal_sum('Cripto vs Liquidez',list(portfolio.values()))
    _goal_sum('Distribución por Tier',list(tiers.values()))
    for t,vals in custody.items():_goal_sum('Custodia '+t,list(vals.values()))
    if 'balancer_allocated_usdt' in groups['liquidity']:
        raise SettingsError('La reserva Balancer se deriva automáticamente del porcentaje; no se admite monto manual')
    cap_keys=('balancer_cap','trading_cap')
    if any(k in groups['liquidity'] for k in cap_keys):
        if not all(k in groups['liquidity'] for k in cap_keys):
            raise SettingsError('Se requieren ambos topes de reservas')
        for k in cap_keys:_goal_fraction(groups['liquidity'][k],k)
    if 'balancer_min_o2_o4' in groups['liquidity']:
        _goal_fraction(groups['liquidity']['balancer_min_o2_o4'],'Umbral mínimo O2/O4')
    if not isinstance(token_targets, list) or len(token_targets) != len(expected):
        raise SettingsError('Se requiere un objetivo por cada token activo')
    targets={}
    for entry in token_targets:
        if not isinstance(entry,dict):raise SettingsError('Objetivo token inválido')
        token=entry.get('token')
        if token not in expected or token in targets or entry.get('tier')!=expected[token]:
            raise SettingsError('Token duplicado, desconocido o Tier alterado')
        targets[token]=_goal_fraction(entry.get('target'),'Objetivo '+token)
    for tier,share in tiers.items():
        if abs(sum(targets[t] for t in expected if expected[t]==tier)-share)>1e-8:
            raise SettingsError('Los objetivos de '+tier+' deben sumar exactamente '+str(share*100)+'%')
    _goal_sum('Objetivos de tokens activos',list(targets.values()))
    return portfolio,tiers,liquid,custody,targets


def prepare_changes(raw, category, entries, *, evidence, as_of_date=None):
    """Preview against complete source copy, then return address/value writes.
    User cannot send arbitrary A1 ranges. Confirming a pivot requires a
    dated price, evidence, administrator session, preview and explicit publish.
    A confirmed pivot (and its date) cannot be replaced by an estimate.
    """
    if category not in VALID_CATEGORIES:raise SettingsError('Sección no permitida')
    _ensure_one(entries,category)
    if not isinstance(evidence,str) or len(evidence.strip())<8 or len(evidence)>400:
        raise SettingsError('Se requiere justificación/evidencia de al menos 8 caracteres')
    if as_of_date is not None:
        try:datetime.strptime(as_of_date,'%Y-%m-%d')
        except (ValueError,TypeError):raise SettingsError('fecha de corte YYYY-MM-DD inválida')
    if category in ('units','liquidity') and not as_of_date:
        raise SettingsError('Las actualizaciones de unidades o liquidez requieren fecha de corte')
    b=deepcopy(raw)
    updates=[]
    seen=set()
    def change(name,row,col,value):
        k=(name,row,col)
        if k in seen:raise SettingsError('Campo duplicado')
        seen.add(k);_set(b,name,row,col,value);updates.append((name,row,col,value))
    positions={r[0]:i for i,r in enumerate(b[SHEETS['positions']]) if r and r[0] in ('BTC','ETH','SOL','LINK','HYPE','HBAR','SUI','ONDO','PUMPFUN','PLUME','VIRTUAL','PEPE')}
    if category=='portfolio_goals':
        published_goals=portfolio_goals_data(raw)
        portfolio, tier_shares,liq_mix,custody_shares,token_targets=_goal_entries(entries, published_goals)
        liquid_entry=next(e for e in entries if e['group']=='liquidity')
        for field,key in [('balancer_cap','BALANCER_MAX_PORTFOLIO_FRACTION'),
                          ('trading_cap','TRADING_MAX_PORTFOLIO_FRACTION')]:
            if field in liquid_entry:
                row=_find_row(b,'parameters',key,column=1)
                if _get(b,'parameters',row,5)!='APROBADO':raise SettingsError(key+': no aprobado')
                value=_goal_fraction(liquid_entry[field],key)
                if value!=_get(b,'parameters',row,2):
                    change('parameters',row,2,value)
                    change('parameters',row,7,'Aprobación administrativa KairosWeb · '+evidence.strip()[:95])
        if 'balancer_min_o2_o4' in liquid_entry:
            key='BALANCER_MIN_O2_O4_PORTFOLIO_FRACTION'
            value=_goal_fraction(liquid_entry['balancer_min_o2_o4'],key)
            try:row=_find_row(b,'parameters',key,column=1)
            except SettingsError:
                row=len(b[SHEETS['parameters']])
                if row+4>230:raise SettingsError('Sin espacio para umbral Balancer')
                metadata=['LIQUIDEZ',key,value,'number','fraction_portfolio','APROBADO',
                          'BALANCER','KairosWeb Settings · '+evidence.strip()[:100],
                          'Si (liquidez total - QF) / P < umbral: reserva Balancer 0. Antes de reservas/compromisos; sin cancelarlos.', 'ALTA']
                for col,val in enumerate(metadata):change('parameters',row,col,val)
            else:
                if _get(b,'parameters',row,5)!='APROBADO':raise SettingsError('Umbral Balancer no aprobado')
                if value!=_get(b,'parameters',row,2):
                    change('parameters',row,2,value)
                    change('parameters',row,7,'KairosWeb Settings · '+evidence.strip()[:100])
        # Preserve the zero weights for retired assets.
        for token, target in token_targets.items():
            row = positions[token]
            if abs(float(_get(b,'positions',row,3))-target)>1e-11:
                change('positions',row,3,target)
        for tier,parts in custody_shares.items():
            row=_find_row(b,'custody',tier)
            for col,k in [(1,'hodl'),(2,'core'),(3,'exchange')]:
                if abs(float(_get(b,'custody',row,col))-parts[k])>1e-11:change('custody',row,col,parts[k])
        strategic_changed = any(
            abs(old[key]-value)>1e-11 for old, new in (
                (published_goals['portfolio'], portfolio), (published_goals['tiers'], tier_shares),
                *((published_goals['custody'][tier], shares) for tier, shares in custody_shares.items()),
            ) for key, value in new.items()
        )
        if liq_mix is not None or strategic_changed:
            # 08_INTEGRAL remains target-only and is recalculated for compatibility
            # with the historical goal table; registered C/E historical cells stay untouched.
            base=_numeric(_get(b,'integral',_find_row(b,'integral','Capital inicial histórico'),1),'capital histórico')
            protected=sum(tier_shares[t]*(custody_shares[t]['hodl']+custody_shares[t]['core']) for t in tier_shares)
            if liq_mix is None:
                # Keep the historical Liquidez/Trading split inside the strategic objective.
                liquid_target = float(_get(b,'integral',_find_row(b,'integral','Liquidez'),1))
                trading_target = float(_get(b,'integral',_find_row(b,'integral','Trading'),1))
                total_target = liquid_target + trading_target
                trading_share = trading_target / total_target if total_target else 0.
            else:
                trading_share = liq_mix['trading']
            allocations={'HODL + Core':base*portfolio['crypto']*protected,
                         'Exchange':base*portfolio['crypto']*(1-protected),
                         'Liquidez':base*portfolio['liquidity']*(1-trading_share),
                         'Trading':base*portfolio['liquidity']*trading_share}
            values={key:round(amount,2) for key,amount in allocations.items()}
            values['Exchange']=round(values['Exchange']+(base-sum(values.values())),2)
            for segment,amount in values.items():
                row=_find_row(b,'integral',segment)
                if abs(float(_get(b,'integral',row,1))-amount)>1e-8:change('integral',row,1,amount)
        # Store the previously missing liquidity split as a SINGLE complete
        # approval, instead of guessing that Balancer's executable floor equals
        # its strategic planning percentage.
        for part,value in (liq_mix or {}).items():
            key=GOAL_LIQ_KEYS[part]
            try:row=_find_row(b,'parameters',key,column=1)
            except SettingsError:
                row=len(b[SHEETS['parameters']])
                if row+4>230:raise SettingsError('Sin espacio en el rango de lectura de 12_PARAMETROS_KAIROS')
                metadata=['GESTION_PORTAFOLIO',key,value,'number','fraction_liquidity',
                          'APROBADO','PLANIFICACION','KairosWeb Settings · '+evidence.strip()[:100],
                          'Porcentaje objetivo de liquidez; NO acredita reservas ni altera reglas de ejecución.', 'ALTA']
                for col,val in enumerate(metadata):change('parameters',row,col,val)
            else:
                if _get(b,'parameters',row,5)!='APROBADO':raise SettingsError(key+': no está aprobado')
                if abs(float(_get(b,'parameters',row,2))-value)>1e-11:change('parameters',row,2,value)
        # New v2.0.41: approved % of physical USDT is the sole budget source.
        # BALANCER_RESERVE_ASSIGNED_USDT can remain a Sheets calculated display
        # cell, but MUST NOT be manually overwritten during goal publication.
        from liquidity_reserves import derive_balancer_allocation, LiquidityPolicyError
        physical=sum(_numeric(r[1],'USDT '+str(r[0])) for r in b[SHEETS['liquidity']][1:] if len(r)>2 and r[2] in ('OPERATIVO','TRADING_QF'))
        nonqf=sum(_numeric(r[1],'USDT '+str(r[0])) for r in b[SHEETS['liquidity']][1:] if len(r)>2 and r[2]=='OPERATIVO')
        if nonqf<0 or nonqf>physical:raise SettingsError('Liquidez QF inconsistente')
        # Live reserve is capped by non-QF cash and may be disabled by threshold.
        # The four independent sums and 12-token totals were validated above;
        # parse_master then verifies all portfolio/accounting invariants.
    if category in ('units','targets','pivots'):
        for x in entries:
            token=x.get('token')
            if token not in positions:raise SettingsError('Token no permitido')
            row=positions[token]
            if category=='units':
                vals=[_numeric(x.get(k),k) for k in ('hodl','core','exchange','investment_total')]
                units=sum(vals[:3]);cost=vals[3]
                if units<=0:raise SettingsError('No puede quedar un activo con unidades totales cero; conservar integridad de costo medio')
                for col,val in [(4,vals[0]),(5,vals[1]),(6,vals[2]),(9,cost),(13,units),(10,as_of_date),(11,'KairosWeb Settings · '+evidence.strip()[:95])]:
                    change('positions',row,col,val)
                # For the preview only: formulas recompute asynchronously in Sheets.
                _set(b,'positions',row,7,units);_set(b,'positions',row,8,cost/units if units else 0);_set(b,'positions',row,12,'OK')
            elif category=='targets':
                tier=x.get('tier');target=_numeric(x.get('target'), 'target')
                if tier not in ('T1','T2','T3') or target>1:raise SettingsError('Tier o target inválido')
                change('positions',row,2,tier);change('positions',row,3,target)
            else:
                prow=_find_row(b,'pivots',token)
                original=raw[SHEETS['pivots']][prow]
                try:before=wave_row(original)
                except WavePivotError as exc:raise SettingsError(str(exc)) from exc
                # Storing individual per-wave states in S:W and O3/O4/O5 dates in X:Z
                # requires no Sheet schema change (columns 19-26 were vacant).
                for col,heading in HEADERS.items():
                    actual=_get(b,'pivots',0,col)
                    if actual not in (None,'',heading):raise SettingsError('07_PIVOTES: conflicto en columna nueva '+str(col+1))
                    if actual!=heading and (('pivots',0,col) not in seen):change('pivots',0,col,heading)
                prior_cl=before['cycle_low']
                prior_day=before['cl_date']
                cl=prior_cl
                if 'cycle_low' in x:
                    cl=None if x['cycle_low'] is None else _numeric(x['cycle_low'],'Cycle Low')
                    if cl is not None and cl<=0:raise SettingsError('Cycle Low debe ser positivo')
                try:dateval=date_iso(x.get('cl_date',prior_day))
                except WavePivotError as exc:raise SettingsError(str(exc)) from exc
                cl_state=normalized_status(x.get('cl_status',before['cl_status']))
                if cl_state not in CL_STATES:raise SettingsError(f'{token} CL: estado no permitido')
                if before['cl_status']=='CONFIRMADO' and (cl_state!='CONFIRMADO' or cl!=prior_cl or dateval!=prior_day):
                    raise SettingsError(f'{token} CL CONFIRMADO: pivote inmutable')
                if before['waves']['o1']['status']=='CONFIRMADO' and (cl!=prior_cl or dateval!=prior_day):
                    raise SettingsError(f'{token} CL bloqueado por O1 confirmado')
                if before['cl_status']=='PROPUESTO' and cl_state=='CONFIRMADO':
                    raise SettingsError(f'{token} CL: primero valida 5L/5R + BOS y publica VALIDADO')
                if cl_state!='PROPUESTO' and (cl is None or not dateval):
                    raise SettingsError(f'{token} CL: validación requiere precio y fecha UTC')
                if before['cl_status']=='VALIDADO' and cl_state=='CONFIRMADO':
                    snapshot=_get(b,'control',_find_row(b,'control','snapshot_id'),1)
                    if not verify_review('CONFIRM|'+token+'|cl',cl,dateval,snapshot,x.get('cl_confirmation_proof')):
                        raise SettingsError(token+' CL: confirmación requiere pivote semanal HL/LH verificado por MCP')
                if cl_state=='VALIDADO' and (before['cl_status']!='VALIDADO' or cl!=prior_cl or dateval!=prior_day):
                    snapshot=next((str(r[1]) for r in raw[SHEETS['control']] if r and r[0]=='snapshot_id'),None)
                    if not verify_review(token,cl,dateval,snapshot,x.get('cl_review_proof')):
                        raise SettingsError(f'{token} CL: requiere revisión MCP semanal 5L/5R+BOS válida para este snapshot')
                if before['cl_status']=='VALIDADO' and cl_state=='CONFIRMADO' and (cl!=prior_cl or dateval!=prior_day):
                    raise SettingsError(f'{token} CL: la confirmación debe conservar precio y fecha técnicamente validados')
                if cl!=prior_cl:change('pivots',prow,1,cl)
                if dateval!=prior_day:change('pivots',prow,2,dateval)
                if cl_state!=before['cl_status']:change('pivots',prow,CL_STATUS_COL,cl_state)
                just_confirmed=False
                for wave in WAVES:
                    prior=before['waves'][wave]
                    new_state=normalized_status(x.get(wave+'_status',prior['status']))
                    if new_state not in PIVOT_STATES:raise SettingsError('Estado inválido de '+wave.upper())
                    price=prior['price']
                    if wave in x:
                        price=None if x[wave] is None else _numeric(x[wave],wave)
                        if price is not None and price<=0:raise SettingsError(wave.upper()+': precio debe ser positivo')
                    try:new_date=date_iso(x.get(wave+'_date',prior['date']))
                    except WavePivotError as exc:raise SettingsError(str(exc)) from exc
                    if prior['status']=='CONFIRMADO':
                        if (new_state!='CONFIRMADO' or price!=prior['price'] or new_date!=prior['date']):
                            raise SettingsError(f'{token} {wave.upper()}: pivote CONFIRMADO inmutable; revisión formal separada requerida')
                        continue
                    if new_state!='PROPUESTO' and (price is None or not new_date):
                        raise SettingsError(f'{token} {wave.upper()}: estado validado exige precio y fecha UTC')
                    if prior['status']=='PROPUESTO' and new_state=='CONFIRMADO':
                        raise SettingsError(f'{token} {wave.upper()}: primero publica VALIDADO; después CONFIRMADO')
                    if new_state=='VALIDADO' and (prior['status']!='VALIDADO' or price!=prior['price'] or new_date!=prior['date']):
                        snapshot=next((str(r[1]) for r in raw[SHEETS['control']] if r and r[0]=='snapshot_id'),None)
                        if not verify_review(token+'|'+wave,price,new_date,snapshot,x.get(wave+'_review_proof')):
                            raise SettingsError(f'{token} {wave.upper()}: necesita evidencia MCP semanal firmada para VALIDADO')
                    if new_state=='CONFIRMADO':
                        snapshot=_get(b,'control',_find_row(b,'control','snapshot_id'),1)
                        if not verify_review('CONFIRM|'+token+'|'+wave,price,new_date,snapshot,x.get(wave+'_confirmation_proof')):
                            raise SettingsError(token+' '+wave.upper()+': confirmación requiere pivote semanal HL/LH verificado por MCP')
                        if prior['status']!='VALIDADO' or price!=prior['price'] or new_date!=prior['date']:
                            raise SettingsError(f'{token} {wave.upper()}: confirma solo un VALIDADO publicado sin modificar anclas')
                        just_confirmed=True
                    if price!=prior['price']:change('pivots',prow,PRICE_COLS[wave],price)
                    if new_date!=prior['date']:change('pivots',prow,DATE_COLS[wave],new_date)
                    if new_state!=prior['status']:change('pivots',prow,STATE_COLS[wave],new_state)
                if just_confirmed or (before['cl_status']!='CONFIRMADO' and cl_state=='CONFIRMADO'):
                    change('pivots',prow,16,datetime.now(timezone.utc).isoformat().replace('+00:00','Z'))
                    change('pivots',prow,15,'KairosWeb · confirmación manual individual; '+evidence.strip()[:80])
                    change('pivots',prow,14,'CONFIRMACIONES_POR_ONDA')
                elif any(key in x for key in ('cycle_low','cl_status','o1','o2','o3','o4','o5')):
                    change('pivots',prow,14,'PENDIENTE_CERTIFICACION')
                    change('pivots',prow,15,'KairosWeb · candidatos sin certificación; '+evidence.strip()[:80])
    elif category=='tier_custody':
        for x in entries:
            tier=x.get('tier')
            if tier not in ('T1','T2','T3'):raise SettingsError('Tier inválido')
            row=_find_row(b,'custody',tier)
            a=[_numeric(x.get(k),k) for k in ('hodl','core','exchange')]
            if abs(sum(a)-1)>1e-8:raise SettingsError(tier+': custodia debe sumar 100%')
            for c,val in zip((1,2,3),a):change('custody',row,c,val)
    elif category=='liquidity':
        for x in entries:
            venue=x.get('venue');row=_find_row(b,'liquidity',venue)
            if _get(b,'liquidity',row,2) not in ('OPERATIVO','TRADING_QF'):
                raise SettingsError('Venue no permitido')
            change('liquidity',row,1,_numeric(x.get('usdt'),'USDT'))
            change('liquidity',row,3,as_of_date)
            change('liquidity',row,4,'KairosWeb Settings · '+evidence.strip()[:90])
    elif category=='capital_targets':
        # Objective percentages live in 08_INTEGRAL as *amounts* (B11:B14).
        # Google formulas D11:D14 = Bxx/$B$5 must remain untouched.
        # Historical actuals C/E, the realized-loss segment, and physical QF
        # in 03_LIQUIDEZ are NEVER changed by objective edits.
        capital=_numeric(_get(b,'integral',_find_row(b,'integral','Capital inicial histórico'),1),
                         'Capital inicial histórico')
        if capital<=0:raise SettingsError('08_INTEGRAL: capital histórico inválido')
        for x in entries:
            segment=x.get('segment')
            if segment not in CAPITAL_TARGET_SEGMENTS:
                raise SettingsError('08_INTEGRAL: segmento objetivo no editable')
            fraction=_numeric(x.get('target'),segment+' objetivo')
            if fraction>1:raise SettingsError(segment+': objetivo debe estar entre 0% y 100%')
            row=_find_row(b,'integral',segment)
            change('integral',row,1,round(capital*fraction,2))
        total=sum(_numeric(_get(b,'integral',_find_row(b,'integral',segment),1),segment)
                  for segment in CAPITAL_TARGET_SEGMENTS)
        if abs(total-capital)>.02:
            raise SettingsError('08_INTEGRAL: HODL + Core, Exchange, Liquidez y Trading deben sumar 100% del capital histórico; ajusta otros segmentos para compensar')
    elif category=='orders_fibo':
        if len(entries) != 1:
            raise SettingsError('Guarda un reparto por token y lado a la vez.')
        entry = entries[0]
        token, side = entry.get('token'), entry.get('side')
        if not isinstance(token, str) or side not in ('BUY', 'SELL'):
            raise SettingsError('Token o lado inválido.')
        sheet_token = 'PUMPFUN' if token == 'PUMP' else token
        if sheet_token not in positions or _get(b, 'positions', positions[sheet_token], 2) == 'RETIRADO':
            raise SettingsError('El token no está activo.')
        if token == 'PUMPFUN' or (token == 'BTC' and side == 'SELL'):
            raise SettingsError('Token o lado no permitido.')
        try:
            allocation = validate_allocation(entry.get('percentages'), side)
        except OrderAllocationError as exc:
            raise SettingsError(str(exc)) from exc
        key = parameter_key(token, side)
        value = json.dumps(allocation, separators=(',', ':'))
        try:
            row = _find_row(b, 'parameters', key, column=1)
        except SettingsError:
            row = len(b[SHEETS['parameters']])
            metadata = ['ORDENES', key, value, 'string', '%', 'APROBADO_SIMULACION',
                        'SIMULACION', 'KairosWeb Órdenes · ' + evidence.strip()[:95],
                        'Reparto Fibonacci por token y lado, versión 1.', 'ALTA']
            for col, item in enumerate(metadata):
                change('parameters', row, col, item)
        else:
            source = 'KairosWeb Órdenes · ' + evidence.strip()[:95]
            for col, item in ((2, value), (5, 'APROBADO_SIMULACION'), (7, source)):
                if _get(b, 'parameters', row, col) != item:
                    change('parameters', row, col, item)
    elif category=='parameters':
        for x in entries:
            key=x.get('key')
            if key not in EDITABLE_PARAM_KEYS:raise SettingsError('Parámetro protegido o no implementado: '+str(key))
            is_tranche=key in ALL_TRANCHE_KEYS
            try:row=_find_row(b,'parameters',key,column=1)
            except SettingsError:
                if key=='DRIFT_BAND_RELATIVE_PCT':
                    row=len(b[SHEETS['parameters']])
                    if row+4>230:raise SettingsError('Sin espacio para tolerancia')
                    metadata=['COMPOSICION',key,10.,'number','% relativo al peso objetivo','APROBADO','TODOS','Aprobación usuario · tolerancia relativa 10%', 'INFRA < -tolerancia%; SOBRE > +tolerancia%; NEUTRAL incluye límites. (peso/meta-1)*100.', 'ALTA']
                    # Value/evidence are finalized below; enqueue each cell once.
                    for col,val in enumerate(metadata):
                        if col in (2,7):_set(b,'parameters',row,col,val)
                        else:change('parameters',row,col,val)
                elif not is_tranche:raise
                if is_tranche:
                    # Create one numeric cell per Fibonacci tranche only when an
                    # administrator intentionally publishes it (never on GET).
                    row=len(b[SHEETS['parameters']])
                    if row>=175:raise SettingsError('Sin espacio libre para parámetros Forecast')
                    stage=STAGE_FOR_KEY[key];idx=TRANCHE_KEYS[stage].index(key)
                    label=TRANCHES[stage][idx][1]
                    metadata=['FORECAST',key,float(DEFAULTS[stage][idx]),'number',
                      '% de presupuesto 25% P' if stage in ('o2','o4') else '% de unidades elegibles',
                      'APROBADO_SIMULACION','SIMULACION','KairosWeb Settings · aprobación del usuario',
                      f'{stage.upper()} Fib {label}: tramo independiente del pool congelado de la onda. No modifica la política operativa.', 'ALTA']
                    for col,v in enumerate(metadata):
                        if col in (2,7):_set(b,'parameters',row,col,v)
                        else:change('parameters',row,col,v)
            ptype=_get(b,'parameters',row,3)
            approved=('APROBADO','APROBADO_SIMULACION') if is_tranche else ('APROBADO','APROBADO_CONDICIONAL')
            if _get(b,'parameters',row,5) not in approved:
                raise SettingsError('Parámetro no aprobado')
            value=x.get('value')
            if key=='DRIFT_BAND_RELATIVE_PCT':
                value=_numeric(value,key)
                if value>100:raise SettingsError('Tolerancia: máximo 100%')
            elif is_tranche:
                value=_numeric(value,key)
                if value>100:raise SettingsError(key+': máximo 100%')
            elif ptype in ('number','integer'):
                value=_numeric(value,key)
                if ptype=='integer':
                    if not value.is_integer():raise SettingsError(key+': entero requerido')
                    value=int(value)
                if 'FRACTION' in key or key.endswith('_TARGET') or key.endswith('_BAND') or key=='PROXIMITY_BAND':
                    if value>1:raise SettingsError(key+': debe estar entre 0 y 1')
            else:raise SettingsError('Tipo de parámetro no editable')
            change('parameters',row,2,value)
            change('parameters',row,7,'Aprobación administrativa KairosWeb · '+evidence.strip()[:95])
    if category=='parameters':
        # The first edit to any one of the four stage fields creates a COMPLETE
        # four-row stage. Unchanged defaults are materialized alongside edited
        # values, so partial allocations never enter the published Master.
        originals={r[1]:{'value':r[2],'status':r[5]} for r in raw[SHEETS['parameters']][1:] if len(r)>5 and r[1]}
        baseline=defaults_from_master(originals)
        present={r[1] for r in b[SHEETS['parameters']][1:] if len(r)>1 and r[1]}
        for stage,keys in TRANCHE_KEYS.items():
            if not any(k in present for k in keys):continue
            for idx,key in enumerate(keys):
                if key in present:continue
                row=len(b[SHEETS['parameters']])
                if row>=175:raise SettingsError('Sin espacio libre para parámetros Forecast')
                label=TRANCHES[stage][idx][1]
                fields=['FORECAST',key,float(baseline[stage][idx]),'number',
                        '% de presupuesto 25% P' if stage in ('o2','o4') else '% de unidades elegibles',
                        'APROBADO_SIMULACION','SIMULACION','KairosWeb Settings · aprobación del usuario',
                        f'{stage.upper()} Fib {label}: tramo individual, simulación no ejecutable', 'ALTA']
                for col,val in enumerate(fields):change('parameters',row,col,val)
                present.add(key)
    # Repair derived preview fields without modifying the Google Sheets formulas.
    if category=='liquidity':
        rows=b[SHEETS['liquidity']]
        venue=[r for r in rows[1:] if len(r)>2 and r[2] in ('OPERATIVO','TRADING_QF')]
        liq=sum(r[1] for r in venue);qf=sum(r[1] for r in venue if r[2]=='TRADING_QF')
        for key,val in [('TOTAL LIQUIDEZ',liq),('RESERVA TRADING QF',qf),('USDT OPERATIVO',liq-qf),('Total informado por usuario',liq),('Diferencia de conciliación',0)]:
            row=_find_row(b,'liquidity',key);_set(b,'liquidity',row,1,val)
        change('liquidity',_find_row(b,'liquidity','Total informado por usuario'),1,liq)
    if category in ('units','liquidity'):
        change('control',_find_row(b,'control','fecha_corte'),1,as_of_date)
        if category=='units':
            cost=sum(float(r[9]) for r in b[SHEETS['positions']][1:] if r and r[0] in positions)
            _set(b,'control',_find_row(b,'control','Costo abierto cripto'),1,cost)
        if category=='liquidity':
            liq=float(_get(b,'liquidity',_find_row(b,'liquidity','TOTAL LIQUIDEZ'),1))
            for n,v in [('Liquidez física',liq),('Reserva QF',qf),('USDT operativo',liq-qf)]:_set(b,'control',_find_row(b,'control',n),1,v)
    if category in ('units','liquidity'):
        _set(b,'control',_find_row(b,'control','Capital contable estimado'),1,
             _get(b,'control',_find_row(b,'control','Costo abierto cripto'),1)+_get(b,'control',_find_row(b,'control','Liquidez física'),1))
    if category=='parameters':
        pm={r[1]:r[2] for r in b[SHEETS['parameters']][1:] if len(r)>2 and r[1]}
        for base in ('O5','O3'):
            if abs(float(pm[f'{base}_BTC_PROCEEDS_FRACTION'])+float(pm[f'{base}_USDT_PROCEEDS_FRACTION'])-1)>1e-9:
                raise SettingsError(base+': BTC + USDT debe sumar 100%')
        try:defaults_from_master({r[1]:{'value':r[2],'status':r[5]} for r in b[SHEETS['parameters']][1:] if len(r)>5 and r[1]})
        except ForecastAllocationError as exc:raise SettingsError('Forecast: '+str(exc)) from exc
    if category=='pivots':
        from pivot_timeline import require_timeline
        for entry in entries:
            row=_find_row(b,'pivots',entry['token'])
            try:require_timeline(wave_row(b[SHEETS['pivots']][row]),entry['token'])
            except ValueError as exc:raise SettingsError(str(exc)) from exc
    # Update parameter parse_master O5 policy contract handled by validator.
    try:state=parse_master(b)
    except SheetDataError as exc:raise SettingsError('Validación del Master falló: '+str(exc)) from exc
    from liquidity_reserves import (balancer_reserve_disabled, balancer_purchase_threshold,
                                    reserve_caps_from_master, liquidity_allocation, LiquidityPolicyError)
    try:
        if not balancer_reserve_disabled(state['parameters']):
            reserve_caps_from_master(state['parameters'])
            balancer_purchase_threshold(state['parameters'])
        # All real funds must reconcile. No proposed reduction of QF creates cash.
        physical=state['snapshot']['physical_total_USDT']
        qf=state['snapshot']['trading_real_fixed_USDT']
        liquidity_allocation(physical,qf,0.)
    except LiquidityPolicyError as exc:
        raise SettingsError(str(exc)) from exc
    return updates, state


def parameter_settings_rows(rows):
    """Reserve caps are displayed and edited only in portfolio management."""
    return [{'key':r[1],'module':r[0],'value':r[2],'unit':r[4],
             'type':r[3],'status':r[5],'module_name':r[0],
             'description':r[8] if len(r)>8 else '',
             'source':r[7] if len(r)>7 else '', 'read_only':False}
            for r in rows[1:] if len(r)>=6 and r[1] in EDITABLE_PARAM_KEYS]


def settings_data():
    raw=_remote_data();state=parse_master(raw)
    def rows(name):return raw[SHEETS[name]]
    positions=[{'token':r[0],'tier':r[2],'target':r[3],'hodl':r[4],
                'core':r[5],'exchange':r[6],'investment_total':r[9],'total_units':r[7], 'average_cost':r[8]} for r in rows('positions')[1:] if r and r[0] in state['tokens']]
    liquidity=[{'venue':r[0],'usdt':r[1],'classification':r[2]} for r in rows('liquidity')[1:] if len(r)>2 and r[2] in ('OPERATIVO','TRADING_QF')]
    custody=[{'tier':r[0],'hodl':r[1],'core':r[2],'exchange':r[3]} for r in rows('custody')[1:] if r and r[0] in ('T1','T2','T3')]
    capital_amount=float(next(r[1] for r in rows('integral') if r and r[0]=='Capital inicial histórico'))
    capital_targets=[{'segment':segment,'target':float(next(r[1] for r in rows('integral') if r and r[0]==segment))/capital_amount,
                      'target_usdt':float(next(r[1] for r in rows('integral') if r and r[0]==segment))}
                     for segment in ('Liquidez','Trading','HODL + Core','Exchange')] if capital_amount>0 else []
    params=parameter_settings_rows(rows('parameters'))
    if not any(r['key']=='DRIFT_BAND_RELATIVE_PCT' for r in params):
        params.append({'key':'DRIFT_BAND_RELATIVE_PCT','module':'COMPOSICION','module_name':'COMPOSICION',
            'value':10.,'unit':'% relativo al peso objetivo','type':'number','status':'APROBADO',
            'description':'INFRA < −10%; SOBRE > +10%; NEUTRAL incluye límites. Fórmula: (peso actual / objetivo − 1) × 100. Se escribe al guardar.',
            'source':'Autorización usuario · release 4.6.4; pendiente de persistir en MASTER','read_only':False})

    # 16 separately editable numeric values; draft defaults never edit Sheets.
    existing={r['key'] for r in params}
    defaults=defaults_from_master(state['parameters'])
    for stage,keys in TRANCHE_KEYS.items():
        for i,key in enumerate(keys):
            if key not in existing:
                label=TRANCHES[stage][i][1]
                params.append({'key':key,'module':'FORECAST',
                  'value':defaults[stage][i],
                  'unit':'% de presupuesto 25% P' if stage in ('o2','o4') else '% de unidades elegibles',
                  'type':'number','status':'APROBADO_SIMULACION','module_name':'FORECAST',
                  'description':f'{stage.upper()}: nivel Fibonacci {label}. Uno de cuatro tramos independientes que suman 100%. Solo simulación.',
                  'source':'Distribución simulada inicial; se escribe en Sheet solo al guardar'})
    pivots=[]
    for r in rows('pivots')[1:]:
        if not r or r[0] not in state['tokens']:continue
        w=state['wave_pivots']['PUMP' if r[0]=='PUMPFUN' else r[0]]
        record={'token':r[0], 'cycle_low':w['cycle_low'], 'cl_date':w['cl_date'], 'cl_status':w['cl_status'],
                'status':r[14] if len(r)>14 else None, 'waves':w['waves'],
                'timeline_valid':w['timeline_valid'],'timeline_issues':w['timeline_issues']}
        for wave,item in w['waves'].items():
            record[wave]=item['price'];record[wave+'_date']=item['date'];record[wave+'_status']=item['status']
        pivots.append(record)
    return {'status':'OK','snapshot_id':state['control']['snapshot_id'], 'fecha_corte':state['control']['fecha_corte'],
            'schema_version':'5.0.0','write_configured':bool(os.getenv('KAIROS_GOOGLE_WRITER_JSON')),
            'sections':{'portfolio_goals':portfolio_goals_data(raw),'units':positions,'targets':positions,'tier_custody':custody,'liquidity':liquidity,'capital_targets':capital_targets,'parameters':params,'pivots':pivots},
            'blocked':{'BSI_SELL':'No homologado','TRADINGBOT':'WATCH', 'PIVOTS':'Certificación manual pendiente'}}


HOMOLOGATION_TAB = '25_HOMOLOGACION_HISTORIAL'


def _homologation_sheet_requests(sheetids):
    """Create the ledger only during an authorized write, never on page load."""
    if HOMOLOGATION_TAB in sheetids:
        return [],sheetids[HOMOLOGATION_TAB]
    used=set(sheetids.values())
    sid=2005002501
    while sid in used:sid+=1
    return [{'addSheet':{'properties':{'sheetId':sid,'title':HOMOLOGATION_TAB,
              'gridProperties':{'rowCount':2000,'columnCount':15,'frozenRowCount':1}}}},
            {'updateCells':{'start':{'sheetId':sid,'rowIndex':0,'columnIndex':0},
              'rows':[{'values':[_sval(v) for v in HOMOLOGATION_HEADERS]}],
              'fields':'userEnteredValue'}}],sid


def _certificate_append(sheetid,validated,snapshot_id,published_utc,certified_utc):
    cert=homologation_certificate(validated,snapshot_id,published_utc,certified_utc)
    return {'appendCells':{'sheetId':sheetid,
            'rows':[{'values':[_sval(v) for v in cert]}], 'fields':'userEnteredValue'}}


def homologation_readiness():
    """Admin-only read-only readiness; never creates tabs or credits a certificate."""
    try:
        from google_sheets_master import get_state
        current=get_state(force=True)
        sheetids=_sheet_ids()
    except (SettingsError,SheetDataError) as exc:
        raise _homologation_upstream_failure(exc,'READ') from exc
    h=current.get('homologation') or {}
    ledger_present=HOMOLOGATION_TAB in sheetids
    active=(h.get('status')=='CURRENT' and h.get('source')==HOMOLOGATION_TAB and ledger_present)
    return {'status':'CURRENT' if active else 'PENDING',
            'snapshot_id':current['control']['snapshot_id'],
            'fecha_corte':current['control']['fecha_corte'],
            'ledger_present':ledger_present,'ledger_tab':HOMOLOGATION_TAB,
            'certification_source':h.get('source'),
            'homologation_status':h.get('status','NOT_VERIFIED'),
            'issues':[str(i.get('code')) for i in h.get('issues',[]) if isinstance(i,dict)],
            'recommended_action':'NONE' if active else 'HOMOLOGATE_CURRENT_SNAPSHOT',
            'note':'La ausencia de hoja 25 no implica error en saldos; requiere homologación administrativa.'}


def homologate_current_snapshot(expected_snapshot_id):
    """Admin-only write: validate current published data, create/append an immutable certificate.

    Explicit confirmation required by route. A failed post-write verification must not
    claim success or blindly append a second row: administrator inspects history first.
    """
    if not isinstance(expected_snapshot_id,str) or not expected_snapshot_id.strip():
        raise SettingsError('expected_snapshot_id requerido')
    with WRITE_LOCK:
        try:
            raw=_remote_data()
            current=parse_master(raw)
        except (SheetDataError,SettingsError) as exc:
            raise _homologation_upstream_failure(exc,'READ') from exc
        ctrl=current['control']
        if expected_snapshot_id!=ctrl['snapshot_id']:
            raise HomologationWorkflowError('HOM_SNAPSHOT_CHANGED','VALIDATION',
                'El snapshot publicado cambió. Actualiza Configuración antes de homologar.')
        if current['homologation']['status']=='CURRENT' and current['homologation']['source']==HOMOLOGATION_TAB:
            return {'status':'OK','already_homologated':True,'snapshot_id':expected_snapshot_id,
                    'ledger_tab':HOMOLOGATION_TAB,'verification':'CURRENT',
                    'certification_scope':'BASE_CONTABLE','pending_controls':current['homologation']['pending_controls']}
        try:
            sheetids=_sheet_ids()
        except (SheetDataError,SettingsError) as exc:
            raise _homologation_upstream_failure(exc,'METADATA') from exc
        requests,sid=_homologation_sheet_requests(sheetids)
        now=datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
        try:
            requests.append(_certificate_append(sid,current,expected_snapshot_id,ctrl['publicado_utc'],now))
        except SheetDataError as exc:
            raise HomologationWorkflowError('HOM_VALIDATION_FAILED','VALIDATION',
                'Falló la validación de 12 tokens, targets, custodia, liquidez o QF. No se escribió ninguna certificación.') from exc
        try:
            _api('POST',':batchUpdate',write=True,payload={'requests':requests})
        except (SettingsError,SheetDataError) as exc:
            raise _homologation_upstream_failure(exc,'WRITE') from exc
        from google_sheets_master import invalidate_cache, get_state
        invalidate_cache()
        try:
            verified=get_state(force=True)
        except (SettingsError,SheetDataError) as exc:
            raise HomologationWorkflowError('HOM_WRITE_UNVERIFIED','POST_WRITE_READ',
                'Google aceptó la escritura, pero la lectura posterior falló. Revisa la hoja 25 antes de reintentar para evitar duplicados.',
                write_may_have_committed=True) from exc
        if (verified['control']['snapshot_id']!=expected_snapshot_id or
            verified['homologation']['status']!='CURRENT' or
            verified['homologation']['source']!=HOMOLOGATION_TAB):
            raise HomologationWorkflowError('HOM_WRITE_UNVERIFIED','POST_WRITE_CHECK',
                'La escritura se envió, pero la homologación no quedó CURRENT. Revisa hoja 25 y permisos lectores antes de volver a registrar.',
                write_may_have_committed=True)
        return {'status':'OK','already_homologated':False,'snapshot_id':expected_snapshot_id,
                'certified_utc':now,'ledger_tab':HOMOLOGATION_TAB,'verification':'CURRENT',
                'certification_scope':'BASE_CONTABLE',
                'pending_controls':verified['homologation']['pending_controls']}


def save_changes(data):
    """One atomic Sheets batch. Preview again under lock, reject stale snapshot ID."""
    expected=data.get('expected_snapshot_id');category=data.get('section');entries=data.get('entries')
    evidence=data.get('evidence');as_of_date=(datetime.now(timezone.utc).astimezone(__import__('zoneinfo').ZoneInfo('America/Lima')).date().isoformat() if category in ('units','liquidity') else None)
    with WRITE_LOCK:
        raw=_remote_data();current=parse_master(raw)
        if expected!=current['control']['snapshot_id']:
            raise SettingsError('CONFLICTO: snapshot cambió desde la carga del formulario; recarga Configuración')
        writes,newstate=prepare_changes(raw,category,entries,evidence=evidence,as_of_date=as_of_date)
        now=datetime.now(timezone.utc)
        if not writes:raise SettingsError('No hay cambios')
        new_snapshot='KAIROS-'+now.strftime('%Y%m%dT%H%M%SZ')+'-WEB'
        oldid=current['control']['snapshot_id']
        if category == 'orders_fibo':
            new_snapshot = 'KAIROS-' + now.strftime('%Y%m%dT%H%M%S%fZ') + '-WEB'
        sheetids=_sheet_ids()
        needed={SHEETS[k].split('!')[0].strip("'") for k,_,_,_ in writes}
        needed.update(('01_CONTROL','10_HISTORIAL','18_SETTINGS_AUDITORIA'))
        if not needed.issubset(sheetids):raise SettingsError('Falta una pestaña obligatoria')
        requests=[]
        ledger_requests,homologation_sid=_homologation_sheet_requests(sheetids)
        requests.extend(ledger_requests)
        if category == 'orders_fibo':
            last_row = max(row + 4 for _, row, _, _ in writes)
            meta = _api('GET', '', params={'fields': 'sheets(properties(sheetId,gridProperties(rowCount)))'})
            parameter_sid = sheetids['12_PARAMETROS_KAIROS']
            parameter_properties = next((item['properties'] for item in meta.get('sheets', [])
                                         if item.get('properties', {}).get('sheetId') == parameter_sid), {})
            row_count = parameter_properties.get('gridProperties', {}).get('rowCount')
            if not isinstance(row_count, int):
                raise SettingsError('No se pudo verificar la capacidad de 12_PARAMETROS_KAIROS.')
            if last_row > row_count:
                requests.append({'appendDimension': {'sheetId': parameter_sid, 'dimension': 'ROWS',
                                                     'length': last_row - row_count}})
        # AA is an optional CL status column. Expand atomically with the first
        # authorized pivot publication; never change Google Sheets on a GET.
        if any(name=='pivots' and col>=26 for name,row,col,value in writes):
            meta=_api('GET','',params={'fields':'sheets(properties(sheetId,title,gridProperties(columnCount)))'})
            pivot_meta=next((item['properties'] for item in meta.get('sheets',[])
                             if item.get('properties',{}).get('title')=='07_PIVOTES'),None)
            if not pivot_meta:raise SettingsError('07_PIVOTES no encontrada en el Master')
            if int(pivot_meta.get('gridProperties',{}).get('columnCount',0))<27:
                requests.append({'updateSheetProperties':{'properties':{
                    'sheetId':sheetids['07_PIVOTES'],'gridProperties':{'columnCount':27}},
                    'fields':'gridProperties.columnCount'}})
        audit_entries=[]
        for name,row,col,value in writes:
            previous=_get(raw,name,row,col)
            audit_entries.append([new_snapshot,now.isoformat().replace('+00:00','Z'),category,
                                  SHEETS[name].split('!')[0].strip("'"),str(row+4),str(col+1),
                                  str(previous) if previous is not None else '',str(value),str(evidence).strip()[:250]])
        for name,row,col,value in writes:
            tab=SHEETS[name].split('!')[0].strip("'")
            requests.append({'updateCells':{'start':{'sheetId':sheetids[tab],'rowIndex':row+3,'columnIndex':col},
                                            'rows':[{'values':[_sval(value)]}], 'fields':'userEnteredValue'}})
        def ctrl(key,value):
            i=_find_row(raw,'control',key)
            requests.append({'updateCells':{'start':{'sheetId':sheetids['01_CONTROL'],'rowIndex':i+3,'columnIndex':1},
                                            'rows':[{'values':[_sval(value)]}], 'fields':'userEnteredValue'}})
        ctrl('snapshot_id',new_snapshot)
        ctrl('publicado_utc',now.isoformat().replace('+00:00','Z'))
        ctrl('estado_publicacion','PUBLICADO')
        ctrl('aprobado_por','KairosWeb · autenticación administrativa')
        ctrl('reemplaza_snapshot',oldid)
        ctrl('origen','KairosWeb Settings / '+category)
        ctrl('comentario',str(evidence).strip()[:250])
        # Versioned history: write new entry. Source current counter state is not mutated.
        snapshot_row=[new_snapshot,newstate['control']['fecha_corte'],now.isoformat().replace('+00:00','Z'),
                      'PUBLICADO',12,newstate['snapshot']['physical_total_USDT'],
                      None,
                      'KairosWeb Settings / '+category,oldid,str(evidence).strip()[:250]]
        # Compute declared cost from the validated 02_POSICIONES buffer.
        cost=sum(newstate['snapshot']['holdings_total'][t]*newstate['cost_basis']['PUMP' if t=='PUMPFUN' else t] for t in newstate['tokens'])
        snapshot_row[6]=cost
        requests.append({'appendCells':{'sheetId':sheetids['10_HISTORIAL'],
                         'rows':[{'values':[_sval(v) for v in snapshot_row]}], 'fields':'userEnteredValue'}})
        requests.append({'appendCells':{'sheetId':sheetids['18_SETTINGS_AUDITORIA'],
                         'rows':[{'values':[_sval(v) for v in record]} for record in audit_entries],
                         'fields':'userEnteredValue'}})
        # New snapshot and accounting homologation in one atomic Sheets transaction.
        requests.append(_certificate_append(homologation_sid,newstate,new_snapshot,
                                            now.isoformat().replace('+00:00','Z'),
                                            now.isoformat().replace('+00:00','Z')))
        try:
            _api('POST',':batchUpdate',write=True,payload={'requests':requests})
        except (SettingsError,SheetDataError) as exc:
            raise _homologation_upstream_failure(exc,'PUBLICATION_WRITE') from exc
        from google_sheets_master import invalidate_cache, get_state
        invalidate_cache()
        # Publication and certificate must be visible in the *same* validated reader.
        try:
            verified=get_state(force=True)
        except (SettingsError,SheetDataError) as exc:
            raise HomologationWorkflowError('HOM_PUBLICATION_UNVERIFIED','POST_PUBLISH_READ',
                'Google aceptó la publicación, pero no se pudo releer. Verifica hoja 01 y 25 antes de repetirla.',
                write_may_have_committed=True) from exc
        if (verified['control']['snapshot_id']!=new_snapshot or
            verified['homologation']['status']!='CURRENT' or
            verified['homologation']['source']!=HOMOLOGATION_TAB):
            raise HomologationWorkflowError('HOM_PUBLICATION_UNVERIFIED','POST_PUBLISH_CHECK',
                'Publicación posiblemente aplicada pero homologación no visible como CURRENT. Verifica 01_CONTROL y hoja 25 antes de reintentar.',
                write_may_have_committed=True)
        if category in ('portfolio_goals', 'orders_fibo'):
            # Re-read persisted cells, not only publication metadata. A current
            # certificate cannot prove that every requested percentage persisted.
            persisted=_remote_data()
            persisted_id=_get(persisted,'control',_find_row(persisted,'control','snapshot_id'),1)
            mismatch=persisted_id!=new_snapshot or any(
                not (math.isclose(float(actual),float(value),rel_tol=1e-10,abs_tol=1e-10)
                     if isinstance(value,(int,float)) and not isinstance(value,bool) and isinstance(actual,(int,float))
                     else actual==value)
                for name,row,col,value in writes
                for actual in [_get(persisted,name,row,col)])
            if mismatch:
                code, phase = (('HOM_GOALS_UNVERIFIED', 'POST_PUBLISH_GOALS') if category == 'portfolio_goals'
                               else ('HOM_ORDERS_UNVERIFIED', 'POST_PUBLISH_ORDERS'))
                raise HomologationWorkflowError(code, phase,
                    'Google aceptó la publicación, pero la relectura no coincide con los porcentajes solicitados. Verifica MASTER antes de reintentar.',
                    write_may_have_committed=True)
        return {'status':'OK','snapshot_id':new_snapshot,'previous_snapshot_id':oldid,'section':category,
                'written_fields':len(writes),'published_utc':snapshot_row[2],
                'warning':'Nueva publicación y homologación contable base verificadas; pivotes, BSI y operaciones remotas continúan sujetos a sus propios controles.'}
