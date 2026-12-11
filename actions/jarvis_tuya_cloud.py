"""Tuya account API transport. No Google Home/browser or developer secrets.

Only the explicitly selected device is reachable. Credentials stay in the
private Jarvis configuration; no account response is written to stdout.
"""
from __future__ import annotations
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlparse
from actions.jarvis_tuya_lan import canonical_commands, LANError, TuyaLAN

LOCK = threading.RLock()
EFFECT_STOP = threading.Event()
EFFECT_THREAD = None
EFFECT_ERROR = None
_LAST_FIXED = {}
_FIXED_LOCK = threading.RLock()


def config_path():
    return Path(os.environ.get('JARVIS_TUYA_CONFIG') or Path(__file__).resolve().parents[1]/'config/tuya-direct.json')


def load_config():
    try:
        path = config_path()
        if path.stat().st_size > 2_000_000: raise ValueError
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(data.get('selected_device'), dict) or not isinstance(data.get('auth'), dict): raise ValueError
        return data
    except (OSError, ValueError, AttributeError):
        raise LANError('Vincule primeiro a conta Tuya e selecione a lâmpada em Conectar lâmpada Tuya.') from None


def endpoint_allowed(value):
    parsed = urlparse(str(value))
    host = parsed.hostname or ''
    return parsed.scheme == 'https' and parsed.port in {None, 443} and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment and any(host == domain or host.endswith('.'+domain) for domain in ('iotbing.com','tuya.com','tuyaus.com','tuyaeu.com','tuyacn.com','tuyain.com'))


def manager(config):
    from tuya_sharing import Manager
    # The upstream debug logger includes decrypted account data.
    for name in ('tuya_sharing', 'tuya_sharing.manager', 'tuya_sharing.customerapi', 'tuya_sharing.device', 'tuya_sharing.user'):
        logging.getLogger(name).disabled = True
    auth = config['auth']
    endpoint = auth.get('endpoint')
    if not endpoint_allowed(endpoint): raise LANError('Endpoint Tuya inválido. Refazer a vinculação no app.')
    class TokenListener:
        def update_token(self, token_info):
            # Only replace the token set if this is still the same paired account.
            from actions.jarvis_tuya_address import config_write_lock, atomic_private_json
            path=config_path()
            with config_write_lock(path):
                before=path.read_bytes();latest=json.loads(before.decode('utf-8-sig'))
                if latest.get('auth',{}).get('terminal_id') != auth.get('terminal_id'): return
                latest['auth']['token_info']=token_info
                if not atomic_private_json(path,latest,before):raise LANError('A configuração Tuya mudou durante a renovação.')
    result = Manager(auth['client_id'], auth['user_code'], auth['terminal_id'], endpoint, auth['token_info'], TokenListener())
    original = result.customer_api.session.request
    def bounded(*args, **kwargs):
        kwargs['timeout'] = (5, 12)
        kwargs['allow_redirects'] = False
        response = original(*args, **kwargs)
        if 300 <= response.status_code < 400:
            response.close()
            raise LANError('Redirecionamento da API Tuya bloqueado.')
        return response
    result.customer_api.session.request = bounded
    return result


def _state(api, device_id):
    result = api.get('/v1.0/m/life/ha/devices/detail', {'devIds': device_id})
    if not isinstance(result, dict) or result.get('success') is not True or not isinstance(result.get('result'), list): raise LANError('A API Tuya não confirmou o estado da lâmpada.')
    matches = [d for d in result['result'] if isinstance(d, dict) and d.get('id') == device_id]
    if len(matches) != 1 or matches[0].get('online') is not True: raise LANError('A lâmpada está offline na Tuya. Verifique a energia e o Wi-Fi.')
    raw = matches[0].get('status', [])
    if not isinstance(raw, list): raise LANError('A API Tuya retornou um estado inválido da lâmpada.')
    return {v['code']: v.get('value') for v in raw if isinstance(v, dict) and 'code' in v}


def _comparable(value):
    if isinstance(value, str) and value.lstrip().startswith('{'):
        try: return json.loads(value)
        except ValueError: pass
    return value


def _matches(actual, desired):
    actual, desired = _comparable(actual), _comparable(desired)
    if isinstance(desired, dict):
        return isinstance(actual, dict) and all(_matches(actual.get(k), v) for k, v in desired.items())
    if isinstance(desired, int) and not isinstance(desired, bool):
        return type(actual) in (int, float) and abs(actual-desired) <= 1
    return type(actual) is type(desired) and actual == desired


def _cancel_check(event):
    if event is not None and event.is_set():
        raise LANError('Efeito interrompido. Nenhuma nova cor será enviada.')

def commands_for(request, selected):
    if request.get('scene'):
        from actions.jarvis_tuya_scenes import scene_commands, SceneError
        from actions.jarvis_light_commands import normalize
        allowed={normalize(v) for v in [selected.get('id',''),selected.get('name',''),*selected.get('aliases',[])] if isinstance(v,str) and v}
        if request.get('device') and normalize(request['device']) not in allowed: raise LANError('O comando não corresponde à lâmpada selecionada.')
        try: return scene_commands(request['scene'], request.get('brightness'), selected)
        except SceneError as exc: raise LANError(str(exc)) from None
    return canonical_commands(request, selected)


def _fixed_snapshot(state, selected):
    """Keep only schema-validated fixed-light values, never scene payloads."""
    mode = state.get('work_mode')
    if mode not in {'white', 'colour'}:
        return None
    try:
        spec = TuyaLAN.from_schema({'selected_device': selected})
        switch = spec.point('switch_led', kind='bool')
        work = spec.point('work_mode', kind='enum')
        switch.validate(state.get(switch.code)); work.validate(mode)
        commands = [{'code': switch.code, 'value': state[switch.code]}, {'code': work.code, 'value': mode}]
        if mode == 'white':
            bright = spec.point('bright_value_v2', 'bright_value', kind='int')
            commands.append({'code': bright.code, 'value': bright.validate(state.get(bright.code))})
            temp = spec.points.get('temp_value_v2', spec.points.get('temp_value'))
            if temp:
                commands.append({'code': temp.code, 'value': temp.validate(state.get(temp.code))})
        else:
            colour = spec.point('colour_data_v2', 'colour_data')
            value = _comparable(state.get(colour.code))
            if (colour.cloud_kind or colour.kind) == 'json':
                if not isinstance(value, dict) or set(value) != {'h', 's', 'v'}:
                    return None
                maximum = 1000 if colour.code.endswith('_v2') else 255
                for key, default_high in (('h', 360), ('s', maximum), ('v', maximum)):
                    bounds = colour.limits.get(key, {'min': 0, 'max': default_high})
                    if not isinstance(bounds, dict) or type(value[key]) is not int:
                        return None
                    low, high, step = bounds.get('min'), bounds.get('max'), bounds.get('step', 1)
                    if not all(type(v) is int for v in (low, high, step)) or step <= 0 or not low <= value[key] <= high or (value[key] - low) % step:
                        return None
                value = {key: value[key] for key in ('h', 's', 'v')}
            else:
                colour.validate(value)
            commands.append({'code': colour.code, 'value': value})
        return commands
    except LANError:
        return None


def _restore_commands(device_id, before, selected):
    with _FIXED_LOCK:
        stored = _LAST_FIXED.get(device_id)
        stored = [dict(command) for command in stored] if stored else None
    if not stored:
        raise LANError('Não tenho a cor fixa anterior desta cena após reiniciar o Jarvis. Diga uma cor ou luz branca para encerrar o efeito na lâmpada.')
    # Revalidate the old snapshot against today's selected-device schema.
    previous = {command['code']: command['value'] for command in stored}
    commands = _fixed_snapshot(previous, selected)
    if not commands:
        raise LANError('A configuração fixa anterior não corresponde ao schema atual. Diga uma cor ou luz branca para encerrar a cena.')
    if type(before.get('switch_led')) is not bool:
        raise LANError('A leitura atual de alimentação da lâmpada é inválida. Não alterei a cena.')
    # Stopping a scene must never turn an already-off bulb back on.
    for command in commands:
        if command['code'] == 'switch_led': command['value'] = before['switch_led']
    return commands


def _execute(request, event=None, expected_device_id=None, restore_native=False):
    config = load_config(); selected = config['selected_device']
    device_id = selected.get('id', '')
    if not isinstance(device_id, str) or not re.fullmatch(r'[\w-]{6,128}', device_id): raise LANError('Identificador Tuya inválido.')
    if expected_device_id is not None and device_id != expected_device_id: raise LANError('A lâmpada selecionada mudou. Efeito interrompido sem redirecionar comandos.')
    if restore_native:
        # Validate an optional explicit target without sending the validation
        # command. Internal stop_effect() never reaches this hardware path.
        canonical_commands({'action': 'on', 'device': request.get('device')}, selected)
        commands = None
    else:
        commands = commands_for(request, selected)
    _cancel_check(event)
    engine = manager(config); api = engine.customer_api
    try:
        before = _state(api, device_id)  # Read-only preflight before any command.
        if request.get('preserve_brightness') is True:
            commands=canonical_commands(request,selected,current=before)
        if restore_native:
            if before.get('work_mode') != 'scene':
                if type(before.get('switch_led')) is not bool:
                    raise LANError('Estado da lâmpada inválido. Parada nativa não confirmada.')
                return {'ok': True, 'confirmed': True, 'transport': 'tuya_cloud',
                        'text': 'Repetição local parada. A leitura da lâmpada não mostra uma cena nativa ativa.',
                        'state': {key: before[key] for key in ('switch_led', 'work_mode') if key in before}}
            commands = _restore_commands(device_id, before, selected)
        if not all(command['code'] in before for command in commands):
            raise LANError('A leitura inicial não contém as funções solicitadas. Nenhum comando enviado.')
        _cancel_check(event)  # stop may arrive while the preflight HTTP GET runs.
        entering_scene = any(command['code'] == 'work_mode' and command['value'] == 'scene' for command in commands)
        if entering_scene:
            fixed = _fixed_snapshot(before, selected)
            if fixed is not None:
                with _FIXED_LOCK: _LAST_FIXED[device_id] = fixed
        # Colour JSON is a string in the sharing API. This product's native
        # scene_data_v2 endpoint instead requires the scene object itself.
        # Neither format is retried as a speculative fallback after a write.
        wire = [{**command, 'value': json.dumps(command['value'], separators=(',', ':')) if command['code'] in {'colour_data', 'colour_data_v2'} and isinstance(command['value'], dict) else command['value']} for command in commands]
        result = api.post(f'/v1.1/m/thing/{device_id}/commands', None, {'commands': wire})
        if not isinstance(result, dict) or result.get('success') is not True or result.get('result') is False:
            raise LANError('A Tuya recusou o comando. Alteração não confirmada.')
        for delay in (0.4, 0.8, 1.2):
            if event is not None:
                if event.wait(delay): _cancel_check(event)
            else:
                time.sleep(delay)
            _cancel_check(event)
            state = _state(api, device_id)
            if all(_matches(state.get(c['code']), c['value']) for c in commands):
                if restore_native:
                    with _FIXED_LOCK: _LAST_FIXED.pop(device_id, None)
                    return {'ok': True, 'confirmed': True, 'transport': 'tuya_cloud', 'native_scene_stopped': True,
                            'text': 'Cena nativa encerrada e configuração fixa anterior restaurada.' if state['switch_led'] else 'Cena nativa encerrada. Mantive a lâmpada apagada e restaurei sua configuração fixa anterior.',
                            'state': {command['code']: state[command['code']] for command in commands}}
                if state.get('work_mode') in {'white', 'colour'}:
                    with _FIXED_LOCK: _LAST_FIXED.pop(device_id, None)
                return {'ok': True, 'confirmed': True, 'transport': 'tuya_cloud', 'text': 'Lâmpada confirmou '+(request.get('color', request.get('action', 'a alteração')))+(f" em {request['brightness']}%." if 'brightness' in request else '.')+(' O efeito é executado na própria lâmpada até outra cor ou modo.' if request.get('scene') and request.get('brightness') else ''), 'state': {k:v for k,v in state.items() if k in {'switch_led','work_mode','bright_value','bright_value_v2','temp_value','temp_value_v2','colour_data','colour_data_v2','scene_data_v2'}}}
        return {'ok': False, 'confirmed': False, 'transport': 'tuya_cloud', 'text': 'Tuya recebeu o pedido, mas a leitura de retorno ainda não corresponde. Não repeti o comando.'}
    finally:
        try: api.session.close()
        except Exception: pass


def stop_effect():
    global EFFECT_THREAD
    EFFECT_STOP.set()
    thread = EFFECT_THREAD
    if thread and thread is not threading.current_thread():
        thread.join(timeout=18)
        if thread.is_alive(): raise LANError('Parada solicitada; aguarde terminar o único pedido Tuya em andamento.')
    EFFECT_THREAD = None
    return {'ok': True, 'confirmed': True, 'transport': 'tuya_cloud', 'text': 'Fila local interrompida. Nenhum novo comando será enviado.'}


def apply(request, *, expected_device_id=None):
    global EFFECT_STOP, EFFECT_THREAD, EFFECT_ERROR
    try:
        if not isinstance(request, dict): raise LANError('Comando de luz inválido.')
        with LOCK:
            stop_effect()
            if request.get('action') == 'stop_effect': return _execute(request, restore_native=True)
            if request.get('scene'): return _execute(request)
            values = request.get('value')
            if not isinstance(values, list):
                if expected_device_id is not None:
                    return _execute(request, expected_device_id=expected_device_id)
                return _execute(request)
            if not 1 <= len(values) <= 64: raise LANError('Sequência de cores inválida.')
            interval = request.get('interval', 1)
            if type(interval) not in (int, float) or not 0.3 <= interval <= 3600: raise LANError('Intervalo do efeito inválido.')
            continuous = request.get('continuous', False)
            if type(continuous) is not bool: raise LANError('Repetição do efeito inválida.')
            config = load_config()
            steps = [{**request, 'value': value, 'continuous': False} for value in values]
            for step in steps: canonical_commands(step, config['selected_device'])
            if request.get('brightness') == 0 or request.get('action') in {'on', 'off'}:
                return _execute(steps[0])
            event = EFFECT_STOP = threading.Event()
            EFFECT_ERROR = None
            first = _execute(steps[0], event, config['selected_device']['id'])
            if not first['ok']: return first
            _cancel_check(event)
            if len(steps) == 1 and not continuous:
                event.set()
                return first
            def run():
                global EFFECT_ERROR
                index = 1
                while not event.wait(interval):
                    if index >= len(steps):
                        if not continuous: event.set(); break
                        index = 0
                    try: result = _execute(steps[index], event, config['selected_device']['id'])
                    except LANError as exc: EFFECT_ERROR = str(exc); event.set(); break
                    except Exception: EFFECT_ERROR = 'Efeito interrompido por falha Tuya. Nenhum pedido será repetido.'; event.set(); break
                    if not result['ok']: EFFECT_ERROR = result['text']; event.set(); break
                    index += 1
            EFFECT_THREAD = threading.Thread(target=run, daemon=True); EFFECT_THREAD.start()
            return {**first, 'text': 'Primeira cor confirmada pela Tuya. '+('Efeito ativo até outra cor ou parar efeito.' if continuous else 'Sequência local iniciada.')+' A velocidade depende da resposta da nuvem; para mudança rápida use LAN.'}
    except LANError as exc:
        return {'ok': False, 'confirmed': False, 'transport': 'tuya_cloud', 'text': str(exc)}
    except Exception:
        return {'ok': False, 'confirmed': False, 'transport': 'tuya_cloud', 'text': 'Conexão Tuya indisponível. Verifique a vinculação e a internet. Nenhuma repetição automática.'}


def effect_status():
    return {'active': bool(EFFECT_THREAD and EFFECT_THREAD.is_alive() and not EFFECT_STOP.is_set()), 'error': EFFECT_ERROR}
