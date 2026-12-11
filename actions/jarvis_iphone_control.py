"""Loopback client for the paired iPhone receiver. Never sends Windows media keys."""
from pathlib import Path
import json
import os
from urllib.request import Request
from actions.loopback_http import open_loopback


def relay_config_path():
    root = Path(os.environ.get('MARK_XL_DIR') or Path(__file__).resolve().parent.parent)
    return root / 'config' / 'iphone-voice-relay.json'


def iphone_control(parameters=None, **_):
    params = parameters or {}
    action = str(params.get('action') or params.get('mode') or 'status').lower().strip()
    action = {'brightness':'brilho','set_brightness':'brilho','set_volume':'volume',
              'torch_on':'lanterna_ligar','flashlight_on':'lanterna_ligar',
              'torch_off':'lanterna_desligar','flashlight_off':'lanterna_desligar'}.get(action,action)
    path = relay_config_path()
    if not path.is_file(): return 'Abra o painel do Jarvis e escolha Conectar iPhone para ativar o receptor.'
    try:
        config = json.loads(path.read_text(encoding='utf-8'))
        payload = None
        endpoint = '/v1/admin/status'
        if action in {'connect','pair','setup','conectar'}:
            endpoint,payload = '/v1/admin/pair',{}
        elif action in {'brilho','volume','lanterna_ligar','lanterna_desligar','volume_up','volume_down'}:
            endpoint = '/v1/admin/command'
            payload = {'action':'volume' if action in {'volume_up','volume_down'} else action}
            if action in {'volume_up','volume_down'}: payload['delta'] = 10 if action=='volume_up' else -10
            elif 'value' in params: payload['value'] = params['value']
            elif 'percentage' in params: payload['value'] = params['percentage']
            elif 'delta' in params: payload['delta'] = params['delta']
        elif action not in {'status','info'}:
            return 'O receptor permite brilho, volume e lanterna do iPhone. Nenhuma tecla do PC foi acionada.'
        request = Request(f'http://127.0.0.1:{int(config["port"])}'+endpoint,
            data=None if payload is None else json.dumps(payload).encode(),
            headers={'Authorization':'Bearer '+config['admin_token'],'Content-Type':'application/json'})
        # The admin token belongs only to this machine's receiver.
        with open_loopback(request, timeout=18) as response:
            result = json.load(response)
        if endpoint.endswith('/pair'): return 'Leia o QR de conexão no visor ou no painel iPhone do Jarvis.'
        if endpoint.endswith('/status'):
            return 'iPhone conectado e recebendo comandos.' if result.get('online') else 'O receptor do iPhone está desconectado. Abra JARVIS+Receber+Comando.'
        return result.get('message') or 'O iPhone não confirmou o resultado.'
    except Exception:
        return 'Não consegui falar com o receptor do iPhone. Confira a conexão no painel do Jarvis.'
