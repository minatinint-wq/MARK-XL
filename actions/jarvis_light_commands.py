"""Control the lamp explicitly paired in the operator's own Tuya configuration."""
import unicodedata

from actions import jarvis_tuya_cloud as cloud
from actions import jarvis_tuya_lan as lan


def normalize(text):
    folded = unicodedata.normalize("NFKD", str(text).casefold())
    return " ".join("".join(c for c in folded if not unicodedata.combining(c)).split())


def configured_light(action, device):
    if not cloud.config_path().is_file():
        return "Configure a lâmpada com JARVIS_TUYA_CONFIG antes de usar o controle Tuya."
    action = {"ligar": "on", "desligar": "off", "estado": "status"}.get(normalize(action), normalize(action))
    if action not in {"on", "off", "status"}:
        return "Use ligar, desligar ou consultar o estado da lâmpada Tuya configurada."
    try:
        # Only one lamp is selected by the operator. Validate even a read-only
        # status request so a named query never describes the wrong device.
        selected = lan._load_config()["selected_device"]
        names = [selected.get("name"), selected.get("id"), *selected.get("aliases", [])]
        if device and normalize(device) not in {"luz", "lampada", *(normalize(n) for n in names if n)}:
            return "O nome solicitado não corresponde à lâmpada configurada."
        local = lan.availability().get("configured")
        if action == "status":
            return lan.status()["text"] if local else "A leitura de estado precisa da conexão Tuya LAN configurada."
        request = {"action": action, "device": selected["id"]}
        if local:
            result = lan.apply(request)
            if result.get("not_sent_to") != selected["id"]:
                return result["text"]
            # The driver certifies that no command reached the LAN device.
            # Never repeat a write whose result is uncertain.
        return cloud.apply(request, expected_device_id=selected["id"])["text"]
    except (OSError, ValueError, KeyError, TypeError, ImportError, lan.LANError):
        return "Não consegui usar a configuração Tuya. Confira o cadastro e as dependências."
