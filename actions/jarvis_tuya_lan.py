"""Direct, schema-bound Tuya LAN lighting. Never guesses numeric data points.

Private config: JARVIS_TUYA_CONFIG or <Jarvis>/config/tuya-direct.json.
Expected: selected_device {id, local_key, ip, version, functions, status_range}
and schema entries {code, dp_id|id, type, values|property}. Schema can be a
list, a JSON-encoded list, or a dictionary keyed by numeric DP / function code.
Cloud functions/status_range may supply types and limits; an explicit schema
mapping must still supply each numeric DP. Optional temperature_kelvin {min,
max, reversed:false} on selected_device records the product's real CCT range.

Encoding reference: TinyTuya BulbDevice.rgb_to_hexvalue, upstream repository.
No cloud/browser calls, credential printing, device discovery, or default DPs.
"""
from __future__ import annotations

import colorsys
from dataclasses import dataclass
import ipaddress
import json
import logging
import math
import os
from pathlib import Path
import re
import sys
import threading
import time
import unicodedata


class LANError(Exception):
    """Messages are constants / schema labels, never third-party exceptions."""


class Cancelled(LANError):
    pass


class PreflightUnavailable(LANError):
    """The initial status query failed, before the first control packet."""


SUPPORTED_CODES = frozenset({'switch_led', 'work_mode', 'bright_value', 'bright_value_v2',
                             'temp_value', 'temp_value_v2', 'colour_data', 'colour_data_v2', 'music_data'})


def _json(value, message):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            raise LANError(message) from None
    return value


def _rows(value):
    value = _json(value, 'Schema Tuya inválido.')
    if value is None:
        return []
    if isinstance(value, list):
        if not all(isinstance(row, dict) for row in value):
            raise LANError('Schema Tuya inválido.')
        return value
    if isinstance(value, dict):
        if isinstance(value.get('result'), (list, dict)):
            return _rows(value['result'])
        if isinstance(value.get('schema'), (list, str)):
            return _rows(value['schema'])
        rows = []
        for key, row in value.items():
            if not isinstance(row, dict):
                raise LANError('Schema Tuya inválido.')
            row = dict(row)
            if str(key).isdigit():
                row.setdefault('dp_id', key)
            else:
                row.setdefault('code', key)
            rows.append(row)
        return rows
    raise LANError('Schema Tuya inválido.')


def _integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _numeric(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _properties(row):
    prop = row.get('property')
    if prop is None:
        prop = row.get('values', {})
    prop = _json(prop, 'Limites Tuya inválidos.')
    if not isinstance(prop, dict):
        raise LANError('Limites Tuya inválidos.')
    type_name = prop.get('type', row.get('type', ''))
    if type_name in {'obj', 'object'}:
        type_name = row.get('value_type', '')
    aliases = {'boolean': 'bool', 'bool': 'bool', 'integer': 'int', 'value': 'int',
               'int': 'int', 'enum': 'enum', 'string': 'string', 'str': 'string',
               'json': 'json', 'raw': 'raw'}
    kind = aliases.get(str(type_name).lower())
    return kind, prop


@dataclass(frozen=True)
class Point:
    code: str
    dp: str
    kind: str
    limits: dict
    cloud_kind: str | None = None

    def validate(self, value):
        if self.kind == 'bool':
            valid = type(value) is bool
        elif self.kind == 'int':
            lo, hi, step = self.range()
            valid = _integer(value) and lo <= value <= hi and (value - lo) % step == 0
        elif self.kind == 'enum':
            choices = self.limits.get('range', [])
            valid = isinstance(choices, list) and all(isinstance(choice, str) for choice in choices) and isinstance(value, str) and value in choices
        elif self.kind in {'string', 'json'}:
            valid = isinstance(value, str) or self.kind == 'json' and isinstance(value, dict)
            maximum = self.limits.get('maxlen', self.limits.get('max_length'))
            if maximum is not None:
                valid = valid and _integer(maximum) and len(json.dumps(value) if isinstance(value, dict) else value) <= maximum
        else:
            valid = False
        if not valid:
            raise LANError('Valor incompatível com o schema da lâmpada.')
        return value

    def range(self):
        lo, hi, step = self.limits.get('min'), self.limits.get('max'), self.limits.get('step', 1)
        if not all(_integer(v) for v in (lo, hi, step)) or lo < 0 or hi <= lo or step <= 0:
            raise LANError('Faixa numérica ausente ou inválida no schema da lâmpada.')
        if self.limits.get('scale', 0) != 0:
            raise LANError('Escala numérica não suportada pelo driver local.')
        return lo, hi, step

    def scaled(self, fraction):
        lo, hi, step = self.range()
        result = lo + round((hi - lo) * fraction / step) * step
        return self.validate(max(lo, min(hi, result)))


def _schema(config, selected, require_dp=True):
    records = {}
    functions = _rows(selected.get('functions', config.get('functions', [])))
    statuses = _rows(selected.get('status_range', config.get('status_range', [])))
    # Cloud specifications supply meaning, not necessarily LAN DP numbers.
    # No hard-coded switch=20 / colour=24 fallback is permitted here.
    schema = _json(selected.get('schema', config.get('schema', [])), 'Schema Tuya inválido.')
    if isinstance(schema, dict) and 'dpids' in schema:
        if not isinstance(schema['dpids'], dict):
            raise LANError('Mapeamento de data points inválido.')
        schema_rows = [{'code': code, 'dp_id': dp} for code, dp in schema['dpids'].items()]
        schema_rows += _rows(schema.get('entries', []))
    else:
        schema_rows = _rows(schema)
    for row in functions + statuses + schema_rows:
        code = row.get('code')
        # Product specifications also contain timers, power-memory, cycle and
        # vendor features. Their unrelated metadata must not invalidate the
        # eight lighting functions this driver can actually address.
        if not isinstance(code, str) or code not in SUPPORTED_CODES:
            continue
        existing = records.setdefault(code, {'dp': None, 'kind': None, 'limits': {}, 'cloud_kind': None})
        dp = row.get('dp_id', row.get('dpId', row.get('id')))
        if dp is not None:
            if isinstance(dp, bool) or not str(dp).isdigit() or not 1 <= int(dp) <= 255:
                raise LANError('Mapeamento de data point inválido.')
            dp = str(int(dp))
            if existing['dp'] and existing['dp'] != dp:
                raise LANError('Schema contém mapeamentos conflitantes.')
            existing['dp'] = dp
        kind, limits = _properties(row)
        if row in functions and kind:
            existing['cloud_kind'] = kind
        if kind:
            if existing['kind'] and existing['kind'] != kind and {existing['kind'], kind} != {'json', 'string'}:
                raise LANError('Schema contém tipos conflitantes.')
            existing['kind'] = kind
        for key, value in limits.items():
            if key in {'type'}:
                continue
            if key in existing['limits'] and existing['limits'][key] != value:
                raise LANError('Schema contém limites conflitantes.')
            existing['limits'][key] = value
    used = {}
    points = {}
    writable = {row['code'] for row in functions if isinstance(row.get('code'), str) and row['code'] in SUPPORTED_CODES}
    for code, data in records.items():
        if (require_dp and data['dp'] is None) or data['kind'] is None:
            continue
        if functions and code not in writable:
            continue
        # Cloud transport addresses functions by code; this is never used as a
        # guessed numeric LAN DP. TuyaLAN.__init__ always requires real DP IDs.
        dp = data['dp'] if data['dp'] is not None else code
        if dp in used and used[dp] != code:
            raise LANError('Data point duplicado no schema Tuya.')
        used[dp] = code
        points[code] = Point(code, dp, data['kind'], data['limits'], data['cloud_kind'])
    return points


def _config_path():
    supplied = os.environ.get('JARVIS_TUYA_CONFIG')
    return Path(supplied) if supplied else Path(__file__).resolve().parents[1] / 'config' / 'tuya-direct.json'


def _load_config():
    try:
        path = _config_path()
        if path.stat().st_size > 2_000_000:
            raise LANError('Configuração Tuya inválida.')
        config = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(config, dict):
            raise LANError('Configuração Tuya inválida.')
        return config
    except (OSError, ValueError, TypeError):
        raise LANError('Conexão direta ainda não configurada neste PC. Vincule a conta Tuya e a lâmpada.') from None


_repair_lock = threading.Lock()
_next_repair = 0.
_repair_running = False


def schedule_address_check(driver):
    global _next_repair, _repair_running
    if driver.version not in (3.4, 3.5):
        return
    with _repair_lock:
        if _repair_running or time.monotonic() < _next_repair:
            return
        _repair_running = True
        _next_repair = time.monotonic() + 30

    def check():
        global _repair_running
        try:
            from actions import jarvis_tuya_address as address
            config = _load_config()
            selected = config['selected_device']
            if (selected.get('id'), selected.get('local_key'), selected.get('ip')) != (driver.device_id, driver.local_key, driver.ip):
                return
            found = address.discover_verified_address(config, sys.modules[__name__], lambda: True)
            if found:
                address.persist_verified_address(_config_path(), config, found, lambda: True)
        except Exception:
            logging.getLogger(__name__).debug('Descoberta local da lâmpada indisponível.')
        finally:
            with _repair_lock:
                _repair_running = False

    threading.Thread(target=check, name='tuya-verificar-endereco', daemon=True).start()


class TuyaLAN:
    @classmethod
    def from_schema(cls, config):
        """Build commands for another transport without LAN credentials/IP."""
        if not isinstance(config, dict) or config.get('schema_version', 1) != 1 or not isinstance(config.get('selected_device'), dict):
            raise LANError('Configuração de funções Tuya inválida.')
        result = cls.__new__(cls)
        result.selected = config['selected_device']
        result.points = _schema(config, result.selected, require_dp=False)
        result.point('switch_led', kind='bool')
        return result

    def __init__(self, config=None, device_factory=None):
        config = _load_config() if config is None else config
        if not isinstance(config, dict) or config.get('schema_version', 1) != 1:
            raise LANError('Versão da configuração Tuya não suportada.')
        selected = config.get('selected_device')
        if not isinstance(selected, dict):
            raise LANError('Selecione uma lâmpada na configuração Tuya.')
        self.selected = selected
        self.device_id = selected.get('id')
        self.local_key = selected.get('local_key')
        self.ip = selected.get('ip')
        if not isinstance(self.device_id, str) or not re.fullmatch(r'[\w-]{6,128}', self.device_id):
            raise LANError('Identificador da lâmpada ausente ou inválido.')
        if not isinstance(self.local_key, str) or len(self.local_key.encode('utf-8')) != 16:
            raise LANError('Chave local da lâmpada ausente ou inválida.')
        try:
            address = ipaddress.ip_address(self.ip)
            if address.version != 4 or not address.is_private or address.is_loopback or address.is_multicast or address.is_unspecified:
                raise ValueError
            self.version = float(selected.get('version'))
            if self.version not in {3.1, 3.2, 3.3, 3.4, 3.5}:
                raise ValueError
        except (ValueError, TypeError):
            raise LANError('IP local ou versão do protocolo Tuya inválidos.') from None
        self.points = _schema(config, selected)
        self.point('switch_led', kind='bool')
        self._factory = device_factory
        self._active = None
        self._active_lock = threading.Lock()
        self._io_lock = threading.RLock()

    def point(self, *codes, kind=None):
        for code in codes:
            point = self.points.get(code)
            if point:
                if kind and point.kind != kind:
                    raise LANError('Tipo de função incompatível no schema da lâmpada.')
                return point
        raise LANError('Função ou mapeamento LAN ausente no schema da lâmpada.')

    def _open(self):
        try:
            factory = self._factory
            if factory is None:
                import tinytuya
                # Third-party debug output can contain the local key/payload.
                logging.getLogger('tinytuya').setLevel(logging.CRITICAL)
                factory = tinytuya.Device
            device = factory(dev_id=self.device_id, address=self.ip, local_key=self.local_key,
                             version=self.version, connection_timeout=0.8,
                             connection_retry_limit=1, connection_retry_delay=0,
                             persist=True)
            device.set_socketRetryLimit(1)
            device.set_socketRetryDelay(0)
            device.set_socketTimeout(0.8)
            device.set_retry(False)
            device.set_dpsUsed({point.dp: None for point in self.points.values()})
            with self._active_lock:
                self._active = device
            return device
        except ImportError:
            raise LANError('TinyTuya não está instalado no Python do Jarvis.') from None
        except Exception:
            raise LANError('Não consegui iniciar a conexão LAN com a lâmpada.') from None

    def cancel(self):
        with self._active_lock:
            active = self._active
        if active is not None:
            try:
                active.close()
            except Exception:
                pass

    @staticmethod
    def _cancelled(event):
        if event is not None and event.is_set():
            raise Cancelled('Efeito interrompido. Nenhuma nova cor será enviada.')

    def _read(self, device):
        # Tuya 3.5 can acknowledge a status query with an empty packet before
        # sending the actual DP state. Receive retries are permitted ONLY for
        # this read; all control writes keep retry=False and are never replayed.
        retry=getattr(device,'set_retry',None);limit=getattr(device,'set_socketRetryLimit',None)
        try:
            if callable(retry):retry(True)
            if callable(limit):limit(2)
            result = device.status()
        except Exception:
            raise LANError('A lâmpada não respondeu à leitura LAN. Estado não confirmado.') from None
        finally:
            if callable(retry):retry(False)
            if callable(limit):limit(1)
        if not isinstance(result, dict) or result.get('Error') or result.get('Err'):
            raise LANError('A lâmpada não respondeu à leitura LAN. Estado não confirmado.')
        dps = result.get('dps', result.get('data', {}).get('dps') if isinstance(result.get('data'), dict) else None)
        if not isinstance(dps, dict) or not dps:
            raise LANError('Leitura LAN sem data points. Estado não confirmado.')
        return {str(key): value for key, value in dps.items()}

    def _mode(self, value):
        point = self.point('work_mode', kind='enum')
        point.validate(value)
        return point.dp, value

    def _colour(self, rgb, brightness):
        point = self.point('colour_data_v2', 'colour_data')
        if point.kind not in {'string', 'json'}:
            raise LANError('Formato de cor incompatível no schema da lâmpada.')
        rgb = rgb.lstrip('#') if isinstance(rgb, str) else ''
        if not re.fullmatch(r'[0-9a-fA-F]{6}', rgb):
            raise LANError('Use RGB hexadecimal de seis dígitos.')
        r, g, b = (int(rgb[index:index + 2], 16) / 255 for index in (0, 2, 4))
        h, s, v = colorsys.rgb_to_hsv(r, g, b)
        v *= brightness / 100
        maximum = 1000 if point.code.endswith('_v2') else 255
        encoded = {'h': round(h * 360) % 360, 's': round(s * maximum), 'v': round(v * maximum)}
        return self._encode_colour(point, encoded)

    def _encode_colour(self, point, encoded):
        maximum = 1000 if point.code.endswith('_v2') else 255
        if any(not _integer(encoded.get(k)) or not 0 <= encoded[k] <= high for k, high in [('h',360),('s',maximum),('v',maximum)]):
            raise LANError('Leitura HSV inválida. Nada foi enviado.')
        for component, actual in encoded.items():
            limits = point.limits.get(component)
            if limits is not None:
                if not isinstance(limits, dict) or not _integer(limits.get('min')) or not _integer(limits.get('max')):
                    raise LANError('Limites HSV inválidos no schema da lâmpada.')
                if not limits['min'] <= actual <= limits['max']:
                    raise LANError('Cor fora da faixa HSV declarada pela lâmpada.')
                step = limits.get('step', 1)
                if not _integer(step) or step <= 0 or (actual - limits['min']) % step or limits.get('scale', 0) != 0:
                    raise LANError('Cor incompatível com a resolução HSV declarada pela lâmpada.')
        if point.limits.get('encoding') == 'json':
            payload = json.dumps(encoded, separators=(',', ':'))
        elif point.code.endswith('_v2'):
            payload = '{h:04x}{s:04x}{v:04x}'.format(**encoded)
        else:
            channel = [round(component * 255) for component in colorsys.hsv_to_rgb(encoded['h']/360, encoded['s']/maximum, encoded['v']/maximum)]
            payload = ''.join(f'{value:02x}' for value in channel) + '{h:04x}{s:02x}{v:02x}'.format(**encoded)
        point.validate(payload)
        return point.dp, payload

    def plan(self, request, current=None):
        if not isinstance(request, dict):
            raise LANError('Comando de luz inválido.')
        target = request.get('device')
        if target is not None:
            allowed = [self.selected.get('id'), self.selected.get('name')]
            aliases = self.selected.get('aliases', [])
            if isinstance(aliases, list):
                allowed.extend(alias for alias in aliases if isinstance(alias, str))
            if not isinstance(target, str) or target.casefold().strip() not in {name.casefold().strip() for name in allowed if isinstance(name, str)}:
                raise LANError('O comando não corresponde à lâmpada selecionada para controle direto.')
        action = request.get('action')
        switch = self.point('switch_led', kind='bool')
        if action in {'on', 'off'}:
            return {switch.dp: action == 'on'}
        if action not in {None, 'set', 'brightness', 'temperature', 'colour', 'color'}:
            raise LANError('Ação de luz não suportada pelo driver LAN.')
        brightness = request.get('brightness', 100)
        if not _integer(brightness) or not 0 <= brightness <= 100:
            raise LANError('Use brilho de zero a cem por cento.')
        if brightness == 0:
            return {switch.dp: False}
        if request.get('preserve_brightness') is True:
            if action != 'brightness' or any(k in request for k in ('value','rgb','temperature_kelvin','scene')):
                raise LANError('Pedido de brilho incompatível com mudança de cor.')
            # Preflight may validate the request without I/O. The executor
            # must resolve the actual register after reading this same device.
            if current is None:return {}
            mode=current.get(self.point('work_mode').dp)
            values={switch.dp:True}
            if mode=='white':
                bright=self.point('bright_value_v2','bright_value',kind='int')
                values[bright.dp]=bright.scaled(brightness/100)
            elif mode=='colour':
                point=self.point('colour_data_v2','colour_data');encoded=current.get(point.dp)
                maximum=1000 if point.code.endswith('_v2') else 255
                if isinstance(encoded,str) and re.fullmatch(r'[0-9a-fA-F]{12}',encoded) and maximum==1000:
                    encoded={k:int(encoded[start:start+4],16) for k,start in [('h',0),('s',4),('v',8)]}
                elif isinstance(encoded,str) and re.fullmatch(r'[0-9a-fA-F]{14}',encoded) and maximum==255:
                    encoded={'h':int(encoded[6:10],16),'s':int(encoded[10:12],16),'v':int(encoded[12:14],16)}
                elif isinstance(encoded,str):
                    try:encoded=json.loads(encoded)
                    except ValueError:raise LANError('Cor atual inválida. Nada foi enviado.') from None
                if not isinstance(encoded,dict):raise LANError('Não consegui ler a cor atual. Nada foi enviado.')
                values.update([self._encode_colour(point,{**encoded,'v':round(maximum*brightness/100)})])
            else:raise LANError('A lâmpada está em cena ou modo desconhecido. Escolha uma cor fixa antes de ajustar só o brilho.')
            return values
        values = {switch.dp: True}
        value = request.get('value', request.get('rgb', request.get('temperature_kelvin')))
        if value is None:
            bright = self.point('bright_value_v2', 'bright_value', kind='int')
            values[bright.dp] = bright.scaled(brightness / 100)
            values.update([self._mode('white')])
        elif _integer(value):
            temperature = self.point('temp_value_v2', 'temp_value', kind='int')
            label = ''.join(c for c in unicodedata.normalize('NFKD', str(request.get('color', '')).casefold()) if not unicodedata.combining(c)).strip()
            white_presets = {'branco quente': 0, 'branca quente': 0, 'branco frio': 1,
                             'branca fria': 1, 'branco neutro': 0.5, 'branca neutra': 0.5}
            if label in white_presets:
                # Native endpoints do not claim an unverified physical Kelvin.
                fraction = white_presets[label]
            else:
                kelvin = self.selected.get('temperature_kelvin')
                if not isinstance(kelvin, dict) or not all(_integer(kelvin.get(k)) for k in ('min', 'max')) or not 1000 <= kelvin['min'] < kelvin['max'] <= 20000:
                    raise LANError('Informe a faixa Kelvin real da lâmpada na configuração local.')
                if not kelvin['min'] <= value <= kelvin['max']:
                    raise LANError('Temperatura fora da faixa Kelvin configurada para a lâmpada.')
                fraction = (value - kelvin['min']) / (kelvin['max'] - kelvin['min'])
                if kelvin.get('reversed', False) is not False:
                    if kelvin.get('reversed') is not True:
                        raise LANError('Direção da temperatura inválida na configuração.')
                    fraction = 1 - fraction
            bright = self.point('bright_value_v2', 'bright_value', kind='int')
            values[bright.dp] = bright.scaled(brightness / 100)
            values[temperature.dp] = temperature.scaled(fraction)
            values.update([self._mode('white')])
        elif isinstance(value, str):
            values.update([self._colour(value, brightness), self._mode('colour')])
        else:
            raise LANError('Cor ou temperatura inválida.')
        return values

    def public_state(self, dps):
        result = {}
        switch = self.point('switch_led')
        if type(dps.get(switch.dp)) is bool:
            result['on'] = dps[switch.dp]
        mode = self.points.get('work_mode')
        if mode and dps.get(mode.dp) in {'white', 'colour', 'scene', 'music'}:
            result['mode'] = dps[mode.dp]
        for codes, key in [(('bright_value_v2', 'bright_value'), 'brightness_native'),
                           (('temp_value_v2', 'temp_value'), 'temperature_native')]:
            point = next((self.points[code] for code in codes if code in self.points), None)
            if point and _integer(dps.get(point.dp)):
                result[key] = dps[point.dp]
        colour = self.points.get('colour_data_v2', self.points.get('colour_data'))
        if colour and isinstance(dps.get(colour.dp), str) and re.fullmatch(r'[0-9a-fA-F]{12}|[0-9a-fA-F]{14}', dps[colour.dp]):
            result['colour_encoded'] = dps[colour.dp].lower()
        return result

    @staticmethod
    def _same(actual, expected):
        if type(actual) is bool or type(expected) is bool:
            return type(actual) is bool and type(expected) is bool and actual == expected
        if isinstance(expected, str) and re.fullmatch(r'[0-9a-fA-F]{12}|[0-9a-fA-F]{14}', expected):
            return isinstance(actual, str) and actual.lower() == expected.lower()
        return type(actual) is type(expected) and actual == expected

    def execute(self, request, event=None):
        with self._io_lock:
            return self._execute(request, event)

    def _execute(self, request, event=None):
        payload = self.plan(request)  # Validate everything before opening a socket.
        self._cancelled(event)
        device = self._open()
        try:
            self._cancelled(event)
            try:
                before = self._read(device)
            except LANError as exc:
                raise PreflightUnavailable(str(exc)) from None
            if request.get('preserve_brightness') is True:
                payload=self.plan(request,current=before)
            if not all(key in before for key in payload):
                raise LANError('Leitura inicial não contém as funções solicitadas. Nada foi enviado.')
            by_dp = {point.dp: point for point in self.points.values()}
            for key in payload:
                by_dp[key].validate(before[key])
            self._cancelled(event)
            try:
                acknowledgement = device.set_multiple_values(payload)
            except Exception:
                raise LANError('Falha no envio LAN. A alteração não foi confirmada e não será repetida.') from None
            if isinstance(acknowledgement, dict) and (acknowledgement.get('Err') or acknowledgement.get('Error')):
                raise LANError('A lâmpada rejeitou o comando LAN. Alteração não confirmada.')
            after = {}
            for attempt in range(3):
                self._cancelled(event)
                # A transient empty ACK/notification cannot turn a physically
                # applied command into an immediate failure. Read again within
                # this bounded confirmation loop, without another control write.
                try:after = self._read(device)
                except LANError:after={}
                if all(key in after and self._same(after[key], value) for key, value in payload.items()):
                    return {'ok': True, 'confirmed': True, 'transport': 'tuya_lan',
                            'text': 'A lâmpada confirmou o ajuste pela rede local.',
                            'state': self.public_state(after)}
                if attempt < 2:
                    if event is not None:
                        event.wait(0.08)
                    else:
                        time.sleep(0.08)
            raise LANError('A leitura da lâmpada divergiu do pedido. Não confirmei o ajuste nem repeti o comando.')
        finally:
            try:
                device.close()
            except Exception:
                pass
            with self._active_lock:
                if self._active is device:
                    self._active = None

    def status(self):
        with self._io_lock:
            return self._status()

    def _status(self):
        device = self._open()
        try:
            state = self._read(device)
            switch = self.point('switch_led')
            if type(state.get(switch.dp)) is not bool:
                raise LANError('Estado de alimentação inválido na leitura LAN.')
            return {'ok': True, 'confirmed': True, 'transport': 'tuya_lan',
                    'text': 'Estado lido diretamente da lâmpada.', 'state': self.public_state(state)}
        finally:
            self.cancel()
            with self._active_lock:
                self._active = None


def _failure(message):
    return {'ok': False, 'confirmed': False, 'transport': 'tuya_lan', 'text': message}


class EffectSupervisor:
    def __init__(self):
        self.lock = threading.RLock()
        self.event = threading.Event()
        self.thread = None
        self.driver = None
        self.error = None
        self.active = False

    def snapshot(self):
        with self.lock:
            return {'active': self.active and not self.event.is_set(), 'error': self.error}

    def stop(self):
        with self.lock:
            event, driver, thread = self.event, self.driver, self.thread
            event.set()  # Interrupts the delay immediately, not after a cycle.
            self.active = False
        if driver is not None:
            driver.cancel()
        if thread and thread is not threading.current_thread():
            thread.join(timeout=2.5)
            if thread.is_alive():
                raise LANError('Parada enviada; aguarde a conexão LAN terminar antes de uma nova cor.')
        return {'ok': True, 'confirmed': True, 'transport': 'tuya_lan',
                'text': 'Efeito interrompido. A lâmpada fica na última cor; nenhum novo passo será enviado.'}

    def start(self, driver, request):
        values = request.get('value')
        if not isinstance(values, list) or not 1 <= len(values) <= 64:
            raise LANError('Sequência de cores inválida.')
        interval = request.get('interval', 0.6)
        if not _numeric(interval) or not 0.3 <= interval <= 3600:
            raise LANError('O intervalo deve ficar entre 0,3 e 3600 segundos.')
        continuous = request.get('continuous', False)
        if type(continuous) is not bool:
            raise LANError('Repetição inválida.')
        steps = [{**request, 'value': value, 'continuous': False} for value in values]
        for step in steps:
            driver.plan(step)
        self.stop()
        if request.get('brightness') == 0:
            # A zero-percent answer is one off command, not an endless effect
            # which repeatedly writes the same off state.
            return driver.execute(steps[0])
        event = threading.Event()
        with self.lock:
            self.event, self.driver, self.error, self.active = event, driver, None, True
            self.thread = None
        try:
            first = driver.execute(steps[0], event)
        except Exception:
            with self.lock:
                if self.event is event:
                    self.active = False
            raise
        if event.is_set():
            raise Cancelled('Efeito interrompido antes do próximo passo.')

        def cycle():
            index = 1
            next_at = time.monotonic() + interval
            try:
                while not event.wait(max(0, next_at - time.monotonic())):
                    if index >= len(steps):
                        if not continuous:
                            return
                        index = 0
                    driver.execute(steps[index], event)
                    index += 1
                    # Aim for the selected step interval while avoiding a
                    # catch-up burst when network readback takes longer.
                    next_at = max(next_at + interval, time.monotonic())
            except Cancelled:
                pass
            except LANError as exc:
                with self.lock:
                    if self.event is event:
                        self.error = str(exc)
            except Exception:
                with self.lock:
                    if self.event is event:
                        self.error = 'Efeito interrompido por falha LAN. Nenhum passo será repetido.'
            finally:
                event.set()
                with self.lock:
                    if self.event is event:
                        self.active = False
        thread = threading.Thread(target=cycle, name='jarvis-tuya-lan-effect', daemon=True)
        with self.lock:
            if event.is_set():
                raise Cancelled('Efeito interrompido antes do próximo passo.')
            self.thread = thread
            thread.start()
        return {**first, 'text': 'Primeira cor confirmada pela lâmpada. Efeito local em execução até você mudar ou parar.' if continuous else 'Primeira cor confirmada pela lâmpada. Sequência local iniciada.',
                'effect': self.snapshot()}


EFFECTS = EffectSupervisor()
_COMMAND_LOCK = threading.RLock()


def canonical_commands(request, device=None, current=None):
    """Return schema-validated {code,value} cloud commands, without any I/O.

    Uses the function's declared cloud type: Json colour becomes {h,s,v};
    String colour retains Tuya's hexadecimal encoding. Never needs local_key.
    """
    config = _load_config() if device is None else device if 'selected_device' in device else {'selected_device': device}
    driver = TuyaLAN.from_schema(config)
    by_dp = {point.dp: point for point in driver.points.values()}
    commands = []
    state=None if current is None else {point.dp:current[point.code] for point in driver.points.values() if point.code in current}
    for dp, value in driver.plan(request,current=state).items():
        point = by_dp[dp]
        if point.code in {'colour_data', 'colour_data_v2'} and (point.cloud_kind or point.kind) == 'json':
            if point.limits.get('encoding') == 'json':
                value = json.loads(value)
            elif point.code.endswith('_v2'):
                value = {'h': int(value[:4], 16), 's': int(value[4:8], 16), 'v': int(value[8:12], 16)}
            else:
                value = {'h': int(value[6:10], 16), 's': int(value[10:12], 16), 'v': int(value[12:14], 16)}
        commands.append({'code': point.code, 'value': value})
    return commands


def availability():
    """Schema/config validation only; never opens a socket or returns secrets."""
    try:
        driver = TuyaLAN()
        return {'configured': True, 'transport': 'tuya_lan', 'functions': sorted(driver.points),
                'effect': EFFECTS.snapshot()}
    except LANError as exc:
        return {'configured': False, 'transport': 'tuya_lan', 'text': str(exc), 'effect': EFFECTS.snapshot()}
    except Exception:
        return {'configured': False, 'transport': 'tuya_lan', 'text': 'Configuração LAN indisponível.'}


def stop_effect():
    try:
        return EFFECTS.stop()
    except LANError as exc:
        return _failure(str(exc))
    except Exception:
        return _failure('Não foi possível confirmar a parada da conexão LAN.')


def apply(request):
    try:
        if not isinstance(request, dict):
            raise LANError('Comando de luz inválido.')
        if request.get('action') == 'stop_effect':
            return stop_effect()
        with _COMMAND_LOCK:
            EFFECTS.stop()
            driver = TuyaLAN()
            if isinstance(request.get('value'), list):
                return EFFECTS.start(driver, request)
            if request.get('continuous'):
                raise LANError('Efeito contínuo requer uma lista de cores.')
            try:
                return driver.execute(request)
            except PreflightUnavailable as exc:
                schedule_address_check(driver)
                return {**_failure(str(exc)), 'not_sent_to': driver.device_id}
    except LANError as exc:
        return _failure(str(exc))
    except Exception:
        return _failure('Falha na conexão direta com a lâmpada. Alteração não confirmada.')


def status():
    try:
        with _COMMAND_LOCK:
            with EFFECTS.lock:
                driver = EFFECTS.driver if EFFECTS.active else None
            # Most Tuya bulbs permit one LAN client: serialize readback with
            # an active effect instead of opening a competing TCP connection.
            reader = driver or TuyaLAN()
            try:
                result = reader.status()
            except LANError:
                if driver is None:
                    schedule_address_check(reader)
                raise
        result['effect'] = EFFECTS.snapshot()
        return result
    except LANError as exc:
        return _failure(str(exc))
    except Exception:
        return _failure('A lâmpada não respondeu pela rede local. Estado não confirmado.')
