"""One-shot native Tuya scene payloads, validated against the selected bulb.

Eight Jarvis recipes use names documented by Tuya's European lighting panel.
These explicit recipes are NOT claimed to reproduce factory scene parameters
or to recall undocumented factory IDs. scene_num 1..8 identifies our recipes;
scene_units describes the actual behavior executed by the bulb firmware.

Primary references:
https://developer.tuya.com/en/docs/iot/product-panel-configuration?id=K9s9rhj4i7z8b
https://developer.tuya.com/en/docs/iot/dj?id=K9i5ql3v98hn3
The first documents four static white scenes and four dynamic RGB scenes.
The second specifies a LIST of scene_units and static/jump/gradient semantics.
There is no network, credential access, thread or per-frame cloud loop here.
"""
from __future__ import annotations
import json
import math
import unicodedata

SCENE_MODES = ('night', 'read', 'working', 'leisure', 'soft', 'colorful', 'dazzling', 'gorgeous')
EXTRA_MODES = ('multicores', 'fade rapido')
PRESET_ORIGIN = 'jarvis_custom_native_scene'
ALIASES = {
    'night':'night', 'noite':'night', 'noturno':'night',
    'read':'read', 'reading':'read', 'leitura':'read', 'ler':'read',
    'working':'working', 'work':'working', 'trabalho':'working', 'trabalhar':'working',
    'leisure':'leisure', 'lazer':'leisure', 'relaxar':'leisure', 'relax':'leisure',
    'soft':'soft', 'suave':'soft',
    'colorful':'colorful', 'colourful':'colorful', 'colorido':'colorful', 'colorida':'colorful',
    'multicores':'multicores', 'multicolor':'multicores', 'fade':'multicores',
    'fade rapido':'fade rapido', 'modo rapido':'fade rapido', 'rapido':'fade rapido', 'cores rapidas':'fade rapido',
    'dazzling':'dazzling', 'deslumbrante':'dazzling',
    'gorgeous':'gorgeous', 'esplendido':'gorgeous', 'esplendida':'gorgeous',
}


class SceneError(ValueError):
    """Only fixed validation messages; never account or device secrets."""


def _get(obj, name, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def _dictionary(value):
    if isinstance(value, str):
        try:value = json.loads(value)
        except (ValueError, TypeError):raise SceneError('Schema de cenas inválido.') from None
    if not isinstance(value, dict):raise SceneError('Schema de cenas ausente ou inválido.')
    return value


def _functions(device):
    raw = _get(device, 'functions', _get(device, 'function', None))
    if isinstance(raw, dict):
        return {str(key): value for key, value in raw.items()}
    if isinstance(raw, list):
        result = {}
        for row in raw:
            code = _get(row, 'code')
            if not isinstance(code, str) or code in result:raise SceneError('Catálogo de funções de cena inválido.')
            result[code] = row
        return result
    raise SceneError('O dispositivo não forneceu funções para cenas nativas.')


def _typed(functions, code, kind):
    row = functions.get(code)
    if row is None or str(_get(row, 'type', '')).casefold() not in kind:
        raise SceneError('A lâmpada não declara as funções necessárias para esta cena.')
    return row


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _bounds(spec):
    spec = _dictionary(spec)
    low, high, step = spec.get('min'), spec.get('max'), spec.get('step', 1)
    if not all(_number(v) for v in (low, high, step)) or low > high or step <= 0 or spec.get('scale', 0) != 0:
        raise SceneError('Limites numéricos da cena são inválidos ou não suportados.')
    return low, high, step


def _validate_number(value, spec):
    low, high, step = _bounds(spec)
    if not _number(value) or not low <= value <= high or abs((value-low)/step-round((value-low)/step)) > 1e-7:
        raise SceneError('Um parâmetro da cena está fora do schema da lâmpada.')


def _scaled(spec, fraction):
    low, high, step = _bounds(spec)
    value = low + round((high-low)*fraction/step)*step
    value = round(value) if value == round(value) else value
    _validate_number(value, spec)
    return value


def _mode(mode):
    if not isinstance(mode, str):raise SceneError('Informe um dos oito modos de cena.')
    key = ''.join(c for c in unicodedata.normalize('NFKD', mode.casefold()) if not unicodedata.combining(c)).strip()
    for prefix in ('modo ', 'cena ', 'scene '):
        if key.startswith(prefix):key = key[len(prefix):]
    if key not in ALIASES:raise SceneError('Modo de cena desconhecido.')
    return ALIASES[key]


def scene_commands(mode, brightness, device):
    """Return canonical cloud commands; caller serializes Json values on wire.

    brightness is 0..100. White recipes use this as the peak brightness;
    Night/Leisure reduce their level, and Soft varies up to this peak.
    The optional device is an SDK CustomerDevice or a selected_device dict.
    Numeric DP IDs are unnecessary: these commands address declared codes.
    """
    mode = _mode(mode)
    if type(brightness) is not int or not 0 <= brightness <= 100:
        raise SceneError('O brilho deve ser um inteiro entre zero e cem.')
    functions = _functions(device)
    _typed(functions, 'switch_led', {'bool', 'boolean'})
    if brightness == 0:return [{'code':'switch_led', 'value':False}]
    work = _typed(functions, 'work_mode', {'enum'})
    if 'scene' not in _dictionary(_get(work, 'values', {})).get('range', []):
        raise SceneError('A lâmpada não declara o modo scene.')
    scene = _typed(functions, 'scene_data_v2', {'json'})
    schema = _dictionary(_get(scene, 'values', {}))
    unit_schema = _dictionary(schema.get('scene_units'))
    if 'items' in unit_schema:unit_schema = _dictionary(unit_schema['items'])
    if 'properties' in unit_schema:unit_schema = _dictionary(unit_schema['properties'])
    for field in ('h','s','v','bright','temperature','unit_switch_duration','unit_gradient_duration'):
        _bounds(unit_schema.get(field))
    allowed = _dictionary(unit_schema.get('unit_change_mode')).get('range', [])
    if not isinstance(allowed, list):raise SceneError('Modos de transição da cena inválidos.')
    # Custom gradient variants reuse the writable gorgeous slot, with their
    # complete explicit units; no undocumented IDs 9 or 10 are emitted.
    scene_num = SCENE_MODES.index(mode)+1 if mode in SCENE_MODES else 8
    _validate_number(scene_num, schema.get('scene_num'))
    peak = brightness/100
    units = []
    def unit(change, seconds, hue=0, saturation=0, level=0, white=0, temperature=0):
        if change not in allowed:raise SceneError('A lâmpada não suporta a transição pedida.')
        value = {'unit_change_mode':change, 'unit_switch_duration':seconds,
                 'unit_gradient_duration':seconds if change == 'gradient' else 0,
                 'h':hue, 's':_scaled(unit_schema['s'], saturation),
                 'v':_scaled(unit_schema['v'], level*peak),
                 'bright':_scaled(unit_schema['bright'], white*peak),
                 'temperature':_scaled(unit_schema['temperature'], temperature)}
        for field, number in value.items():
            if field != 'unit_change_mode':_validate_number(number, unit_schema[field])
        units.append(value)
    if mode in {'night','read','working','leisure'}:
        white, temp = {'night':(.15,0), 'read':(1,.5), 'working':(1,1), 'leisure':(.5,.3)}[mode]
        unit('static', 0, white=white, temperature=temp)
    elif mode == 'soft':
        unit('gradient', 3, hue=120, saturation=1, level=1)
        unit('gradient', 3, hue=120, saturation=1, level=.1)
    else:
        hues = (0,120,240) if mode == 'dazzling' else (0,60,120,180,240,300)
        # Colorful is the fast smooth RGB cycle requested for Jarvis. The
        # firmware runs these units continuously; no timed cloud writes.
        change = 'gradient' if mode in {'colorful','gorgeous','multicores','fade rapido'} else 'jump'
        seconds = {'colorful':1, 'dazzling':1, 'gorgeous':3, 'multicores':3, 'fade rapido':1}[mode]
        for hue in hues:unit(change, seconds, hue=hue, saturation=1, level=1)
    return [{'code':'switch_led','value':True},
            {'code':'scene_data_v2','value':{'scene_num':scene_num,'scene_units':units}},
            {'code':'work_mode','value':'scene'}]
