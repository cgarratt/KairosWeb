"""Token-specific Fibonacci allocations published by Órdenes Web."""
import json
from decimal import Decimal

from wave_structure import BUY_RATIOS, BUY_EXTENSION_RATIOS, SELL_RATIOS


class OrderAllocationError(ValueError):
    pass


def parameter_key(token, side):
    return f'ORDERS_FIB_V1_{token}_{side}_PCT'


def validate_allocation(values, side):
    count = {'BUY': len(BUY_RATIOS) + len(BUY_EXTENSION_RATIOS), 'SELL': len(SELL_RATIOS)}[side]
    if not isinstance(values, list) or len(values) != count:
        raise OrderAllocationError('El reparto debe incluir todos los niveles Fibonacci.')
    hundredths = []
    for value in values:
        if type(value) not in (int, float) or not 0 <= value <= 100:
            raise OrderAllocationError('Cada porcentaje debe estar entre 0 y 100.')
        scaled = Decimal(str(value)) * 100
        if scaled != scaled.to_integral_value():
            raise OrderAllocationError('Cada porcentaje admite hasta dos decimales.')
        hundredths.append(int(scaled))
    if sum(hundredths) != 10000:
        raise OrderAllocationError('Los porcentajes de todos los niveles deben sumar 100 %.')
    return [value / 100 for value in hundredths]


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
    return validate_allocation(values, side)
