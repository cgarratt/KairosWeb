"""Read-only history across the order journal and canonical ledgers."""
from datetime import datetime
from zoneinfo import ZoneInfo

LIMA = ZoneInfo('America/Lima')
VISIBLE_STATES = {'CONFIRMADA', 'EJECUTADA'}
CANONICAL_STATES = {'CONFIRMADA': 'CONFIRMADA', 'FILLED': 'EJECUTADA', 'COMPLETED': 'EJECUTADA'}
VERIFIED_FILLS = {'SI', 'TRUE', 'CONCILIADO', 'VERIFICADO'}


def history_token(value):
    token = str(value or '').strip().upper()
    return 'PUMP' if token == 'PUMPFUN' else token


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        instant = datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
        return instant.astimezone(LIMA) if instant.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _exchange_key(venue, order_id):
    return (venue.strip().casefold(), order_id.strip()) if venue and order_id else None


def build_order_history(registry):
    """Use one row per order and preserve the distinction between states and fills."""
    orders, by_exchange = [], {}
    for record in registry['records']:
        status = record['estado']
        if status not in VISIBLE_STATES:
            continue
        executed = status == 'EJECUTADA'
        order_id = str(record.get('exchange_order_id') or '')
        venue = str(record.get('venue') or '')
        row = {
            'id': order_id or record['kairos_order_id'], 'venue': venue, 'token': history_token(record['token']),
            'side': record['lado'], 'status': status, 'stage': record.get('tramo'),
            'date': _timestamp(record.get('actualizado_utc')), 'date_label': 'Registro de gestión',
            'quantity': record.get('unidades_ejecutadas' if executed else 'unidades_previstas'),
            'source': 'Gestión', 'reconciled': record.get('conciliacion') == 'CONCILIADA_EN_05',
        }
        orders.append(row)
        key = _exchange_key(venue, order_id)
        if key:
            by_exchange[key] = row

    fills = {}
    for cells in registry.get('fill_rows', [])[1:]:
        if len(cells) <= 13 or str(cells[13]).strip().upper() not in VERIFIED_FILLS:
            continue
        key = _exchange_key(str(cells[0] or ''), str(cells[1] or ''))
        if key:
            date = _timestamp(cells[5])
            if key not in fills or (date is not None and (fills[key] is None or date > fills[key])):
                fills[key] = date

    for cells in registry.get('canonical_rows', [])[1:]:
        if len(cells) <= 14 or not cells[14]:
            continue
        status = CANONICAL_STATES.get(str(cells[11]).strip().upper())
        if status is None:
            continue
        venue, order_id = str(cells[0] or ''), str(cells[1] or '')
        key = _exchange_key(venue, order_id)
        existing = by_exchange.get(key)
        executed = status == 'EJECUTADA'
        if existing and existing['status'] == 'EJECUTADA' and not executed:
            continue
        date = fills.get(key) if executed else None
        label = 'Último fill fechado'
        if date is None:
            date = _timestamp(cells[13]) or _timestamp(cells[12])
            label = 'Fecha del registro contable'
        if date is None and existing and existing['status'] == status:
            date, label = existing['date'], existing['date_label']
        row = {
            'id': order_id or (existing['id'] if existing else ''), 'venue': venue, 'token': history_token(cells[2]),
            'side': str(cells[3]).strip().upper(), 'status': status, 'stage': cells[5],
            'date': date, 'date_label': label, 'quantity': cells[8 if executed else 7],
            'source': 'Contabilidad', 'reconciled': executed and key in fills,
        }
        if existing:
            existing.update(row)
        else:
            orders.append(row)
            if key:
                by_exchange[key] = row
    return orders
