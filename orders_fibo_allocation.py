"""Token-specific Fibonacci allocations published by Órdenes Web."""
import json
from decimal import Decimal

from wave_structure import BUY_RATIOS, BUY_EXTENSION_RATIOS, SELL_RATIOS


class OrderAllocationError(ValueError):
    pass


def parameter_key(token, side):
    return f'ORDERS_FIB_V1_{token}_{side}_PCT'


def _allocation_count(side):
    return len(BUY_RATIOS) + len(BUY_EXTENSION_RATIOS if side == 'BUY' else SELL_RATIOS)


def validate_allocation(values, side):
    if not isinstance(values, list) or len(values) != _allocation_count(side):
        raise OrderAllocationError('El reparto debe incluir todos los niveles Fibonacci.')
    if any(type(value) not in (int, float) or not 0 <= value <= 100
           or value != int(value) for value in values):
        raise OrderAllocationError('Cada porcentaje debe ser un entero de 0 a 100.')
    if sum(values) != 100:
        raise OrderAllocationError('Los porcentajes de todos los niveles deben sumar 100 %.')
    return [int(value) for value in values]


def whole_percentages(values):
    decimals = [Decimal(str(value)) for value in values]
    whole = [int(value) for value in decimals]
    remainder = 100 - sum(whole)
    for index in sorted(range(len(values)), key=lambda i: decimals[i] - whole[i], reverse=True)[:remainder]:
        whole[index] += 1
    return whole


def published_allocation(parameters, token, side):
    parameter = parameters.get(parameter_key(token, side))
    if parameter is None:
        return None
    if parameter.get('status') != 'APROBADO_SIMULACION':
        raise OrderAllocationError('El reparto del token no está aprobado en el Master.')
    try:
        values = json.loads(parameter['value'])
    except (KeyError, TypeError, ValueError) as exc:
        raise OrderAllocationError('El reparto guardado del token tiene un formato inválido.') from exc
    if isinstance(values, list) and side == 'SELL' and len(values) == len(SELL_RATIOS):
        values = [0] * len(BUY_RATIOS) + values
    if (not isinstance(values, list) or len(values) != _allocation_count(side)
            or any(type(value) not in (int, float) or not 0 <= value <= 100 for value in values)
            or sum(Decimal(str(value)) for value in values) != 100):
        raise OrderAllocationError('El reparto guardado del token tiene un formato inválido.')
    return values
